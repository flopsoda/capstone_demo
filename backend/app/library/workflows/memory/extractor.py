"""Preference / standing-instruction extraction for 2-tier conversation memory.

Separates durable user rules & preferences (e.g. "앞으로 보고는 CFO 관점으로", "3줄로 요약해 줘")
from episodic conversation turns so standing rules are always injected regardless of topic overlap
and updated/revoked cleanly when the user changes their mind.

Configured by MEMORY_EXTRACT_PREFERENCES:
    llm   (default) — lightweight LLM extraction after agent_end (no latency impact on the answer)
    rule            — deterministic Korean pattern extractor (offline / zero LLM cost)
    off             — disabled (episodic turns only)
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from langchain_core.messages import HumanMessage, SystemMessage

from ....runtime.llm import get_chat_model

log = logging.getLogger("agents")

CATEGORIES = ("instruction", "preference", "context")
ACTIONS = ("upsert", "revoke")

_SYSTEM_PROMPT = """너는 경영진용 AI 비서의 대화 기억 정리기다.
사용자의 이번 발화에서 앞으로의 대화에도 계속 적용되어야 하는 **상시 지시 · 선호 · 지속 기준**만 추출한다.

규칙:
1. 일회성 업무 요청이나 단순 사실 질문("뉴로엣지 뉴스 찾아줘", "지난 회의 알려줘")은 추출하지 않는다 (빈 actions 반환).
2. 다음과 같은 지속 규칙만 추출한다:
   - instruction: 보고 관점(CFO/CEO/CTO 등), 응답 형식(요약, 표, 분량, 언어 등), 항상 지켜야 할 업무 규칙
   - preference: 사용자의 선호 스타일, 관심 영역
   - context: 사용자가 직접 지정해 둔 지속 기준·한도·배경 조건("인수 상한은 2.3조로 기억해 둬")
3. 기존 활성 목록(existing)과 충돌하거나 같은 주제(topic)를 변경하는 지시면 `action: "upsert"`와 함께 `replaces_id`에 기존 id를 적는다.
4. 기존 규칙을 취소·철회("이제 기본으로 돌려줘", "아까 규칙 없애줘")하면 `action: "revoke"`와 `replaces_id`(또는 같은 `topic`)를 적는다.
5. `topic`은 짧은 한국어 분류명(예: "보고 관점", "응답 형식", "뉴로엣지 인수 조건")으로 통일한다.

반드시 아래 JSON 형식만 출력한다(설명·마크다운 없이):
{"actions": [{"action": "upsert"|"revoke", "category": "instruction"|"preference"|"context", "topic": "...", "content": "...", "replaces_id": null|정수}]}
추출할 내용이 없으면 {"actions": []} 를 출력한다."""


@dataclass(frozen=True)
class PreferenceAction:
    action: Literal["upsert", "revoke"]
    category: Literal["instruction", "preference", "context"]
    topic: str
    content: str = ""
    replaces_id: int | None = None


class PreferenceExtractor(Protocol):
    def extract(self, user_text: str, response: str, existing: list[dict[str, Any]]) -> list[PreferenceAction]: ...


def _parse_json(raw: str) -> dict[str, Any] | None:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    m = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _coerce_actions(data: dict[str, Any] | None) -> list[PreferenceAction]:
    if not data or not isinstance(data.get("actions"), list):
        return []
    out: list[PreferenceAction] = []
    for item in data["actions"]:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "").strip().lower()
        category = str(item.get("category") or "instruction").strip().lower()
        topic = " ".join(str(item.get("topic") or "").split())[:80]
        content = " ".join(str(item.get("content") or "").split())[:300]
        replaces = item.get("replaces_id")
        replaces_id = int(replaces) if isinstance(replaces, int) or (isinstance(replaces, str) and replaces.isdigit()) else None
        if action not in ACTIONS or not topic:
            continue
        if category not in CATEGORIES:
            category = "instruction"
        if action == "upsert" and not content:
            continue
        out.append(PreferenceAction(action=action, category=category, topic=topic, content=content, replaces_id=replaces_id))  # type: ignore[arg-type]
    return out


class LLMPreferenceExtractor:
    """Extracts standing instructions/preferences via the configured chat model."""

    def extract(self, user_text: str, response: str, existing: list[dict[str, Any]]) -> list[PreferenceAction]:
        if not user_text.strip():
            return []
        existing_view = [{"id": p["id"], "category": p["category"], "topic": p["topic"], "content": p["content"]} for p in existing]
        prompt = (
            f"[기존 활성 지시 · 선호]\n{json.dumps(existing_view, ensure_ascii=False)}\n\n"
            f"[사용자 발화]\n{user_text.strip()}\n\n"
            f"[AI 응답]\n{response.strip()[:500]}"
        )
        model = get_chat_model()
        reply = model.invoke([SystemMessage(_SYSTEM_PROMPT), HumanMessage(prompt)])
        raw = reply.content if isinstance(reply.content, str) else "".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in reply.content
        )
        return _coerce_actions(_parse_json(raw))


# ---------------------------------------------------------------------------
# Deterministic rule-based extractor (offline tests / zero-LLM fallback)
# ---------------------------------------------------------------------------

_STANDING_CUE = re.compile(r"(앞으로|항상|매번|계속|이제부터|이제\s*는?|바꿔|변경|기억해\s*둬|기억해|유지해)")
_REVOKE_CUE = re.compile(r"(취소|철회|없애|해제|기본으로\s*돌려|원래대로|그만\s*적용|적용하지\s*마)")
_PERSPECTIVE = re.compile(r"(CEO|CFO|CTO|COO|CHRO|재무|기술|전략|법무|보수적|공격적)\s*관점", re.IGNORECASE)
_FORMAT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(\d+)\s*줄\s*(이내|요약|로)"), "응답은 {0}줄 요약 중심으로 간결하게 작성"),
    (re.compile(r"(표|테이블)\s*(형식|로)"), "가능하면 핵심 비교를 표 형식으로 정리"),
    (re.compile(r"(핵심만|간결하게|짧게|결론부터|결론\s*먼저)"), "결론부터 핵심만 간결하게 보고"),
    (re.compile(r"(자세하게|상세하게|구체적으로)"), "배경과 수치를 포함해 상세하게 보고"),
    (re.compile(r"(영어로|영어\s*보고)"), "응답은 영어로 작성"),
)
_CRITERIA = re.compile(r"(상한|한도|기준|마지노선|목표가|예산)(?:은|는|을|를)?\s*([^.,\n]{2,40})")


class RuleBasedPreferenceExtractor:
    """Fast, offline Korean extractor for common standing rules, preferences and revocations."""

    def extract(self, user_text: str, response: str, existing: list[dict[str, Any]]) -> list[PreferenceAction]:
        text = " ".join(user_text.split())
        if not text:
            return []
        by_topic = {p["topic"].strip().lower(): p["id"] for p in existing}
        actions: list[PreferenceAction] = []

        if _REVOKE_CUE.search(text):
            matched_revoke = False
            for p in existing:
                topic = p["topic"]
                if topic in text or any(tok in text for tok in topic.split() if len(tok) >= 2):
                    actions.append(PreferenceAction("revoke", p["category"], topic, replaces_id=p["id"]))
                    matched_revoke = True
            if not matched_revoke and ("관점" in text) and "보고 관점" in by_topic:
                actions.append(PreferenceAction("revoke", "instruction", "보고 관점", replaces_id=by_topic["보고 관점"]))
                matched_revoke = True
            if not matched_revoke and any(w in text for w in ("형식", "요약", "표", "분량")) and "응답 형식" in by_topic:
                actions.append(PreferenceAction("revoke", "preference", "응답 형식", replaces_id=by_topic["응답 형식"]))
                matched_revoke = True
            if not matched_revoke and ("규칙" in text or "지시" in text or "기본" in text) and existing:
                # Revoke the most recently updated instruction/preference when the user says "아까 지시 취소해"
                last = existing[-1]
                actions.append(PreferenceAction("revoke", last["category"], last["topic"], replaces_id=last["id"]))
            return actions

        has_standing = bool(_STANDING_CUE.search(text))

        # 1. Perspective instruction ("앞으로 CFO 관점으로 보고해 줘", "이제 CTO 관점으로 바꿔줘")
        m_persp = _PERSPECTIVE.search(text)
        if m_persp and has_standing:
            who = m_persp.group(1)
            who = who.upper() if who.isascii() else who
            actions.append(PreferenceAction(
                action="upsert",
                category="instruction",
                topic="보고 관점",
                content=f"보고와 검토는 {who} 관점을 중심으로 작성",
                replaces_id=by_topic.get("보고 관점"),
            ))

        # 2. Format preference ("앞으로 3줄 요약으로", "이제 표로 정리해 줘")
        if has_standing:
            for pattern, template in _FORMAT_RULES:
                m_fmt = pattern.search(text)
                if m_fmt:
                    content = template.format(*m_fmt.groups()) if "{0}" in template else template
                    actions.append(PreferenceAction(
                        action="upsert",
                        category="preference",
                        topic="응답 형식",
                        content=content,
                        replaces_id=by_topic.get("응답 형식"),
                    ))
                    break

        # 3. Persistent user criteria ("뉴로엣지 인수 가격 상한은 2.3조로 기억해 둬")
        if re.search(r"(기억해|적용해|기준으로\s*삼|앞으로)", text) and _CRITERIA.search(text) and not m_persp:
            # Extract leading subject if present
            subject = re.split(r"(?:은|는|이|가|의)\s+", text, maxsplit=1)[0][:25].strip()
            topic = f"{subject} 기준" if subject and len(subject) >= 2 else "사용자 기준"
            actions.append(PreferenceAction(
                action="upsert",
                category="context",
                topic=topic,
                content=text[:200],
                replaces_id=by_topic.get(topic.lower()),
            ))

        return actions


def preference_extractor() -> PreferenceExtractor | None:
    """Configured extractor: MEMORY_EXTRACT_PREFERENCES = llm (default) | rule | off."""
    mode = os.environ.get("MEMORY_EXTRACT_PREFERENCES", "llm").strip().lower()
    if mode in ("0", "off", "false", "no", "none"):
        return None
    if mode == "rule":
        return RuleBasedPreferenceExtractor()
    if mode == "llm":
        return LLMPreferenceExtractor()
    raise ValueError(f"MEMORY_EXTRACT_PREFERENCES must be llm, rule or off, got {mode!r}")
