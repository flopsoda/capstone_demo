"""SuperAgentMemory — a Super Agent's 2-tier long-term memory of its direct conversations (runtime.memory.ConversationMemory).

    Tier 1 (Standing preferences / instructions, mem_preferences):
        Kept only when the user asks for it: the Super Agent calls the manage_user_preferences Tool (manage()),
        which stores the user's own words from this request (a rule the request does not contain is refused, so
        neither the model's paraphrase nor a reply ends up as a rule), and lists, replaces and revokes them by id.
        Always injected on direct recall regardless of topic overlap so standing rules are never missed.

    Tier 2 (Episodic turns, mem_turns · mem_chunks · mem_embeddings):
        Each direct exchange (current request, answer, handoffs) kept once per run_id, split into chunks and
        embedded. Recalled by meaning (pgvector) + words (pg_trgm), fused by RRF with a third, lighter ranked list
        by recency (newer first among the candidates: it orders exchanges of near-equal relevance, never a weak
        new one over a strong old one), with context expansion for short or deictic requests ("그 회사",
        "아까", ...). Exchanges already carried in the gateway's [이전 대화] are skipped.

Whose memory: the principal's email (the gateway signs it). A run without one is not remembered, except for a
local demo that names a user (MEMORY_ANONYMOUS_USER). A2A runs are neither recalled nor remembered.
MEMORY_ENABLED=0 turns the memory off.
"""

from __future__ import annotations

import logging
import os
import re
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from ....runtime.events import RunContext
from ....runtime.memory import Recall
from ..meeting_store import KST
from ..news.embed import EmbedUnavailable
from ..news.store import squeeze
from .embedding import MemoryEmbedder, memory_embedder
from .store import CATEGORIES, MemoryStore, PreferenceAction

log = logging.getLogger("agents")

HISTORY_MARK, CURRENT_MARK = "[이전 대화]", "[현재 요청]"
MAX_TURNS = 4            # past episodic exchanges given to the model
MAX_PREFERENCES = 12     # active standing instructions/preferences given to the model
CANDIDATES = 12          # chunks each search returns before fusion
CHUNK_CHARS = 1200       # answer characters per chunk
PROMPT_CHARS = 400       # answer characters of a recalled exchange in the prompt
SHORT_REQUEST = 15       # a request this short ("그거 다시") is searched with the user's previous line too
# Measured with text-embedding-3-small on Korean exchanges:
#   same matter 0.40–0.66, standing instruction against a new request 0.33–0.39, unrelated 0.10–0.32.
# A user without stored rules keeps the floor at 0.30 so the standing instructions said in past exchanges still
# surface; a user whose rules are in Tier 1 gets 0.36 for the episodic search, which cuts unrelated noise.
DEFAULT_MIN_SIMILARITY = 0.30
DEFAULT_EPISODIC_SIMILARITY = 0.36
# Weight of the recency list in the RRF (meaning and words weigh 1 each). The newest of 12 candidates gains at most
# 0.25 × (1/61 − 1/72) ≈ 0.0006 over the oldest, about two ranks of one list near the top (1/61 − 1/63 ≈ 0.0005):
# it reorders exchanges of near-equal relevance, never the 12th match over the best one. 0 turns it off.
DEFAULT_RECENCY_WEIGHT = 0.25
WORD_FLOOR = 0.30        # pg_trgm word_similarity floor of a word hit
RRF_K = 60
# Similarities this close are one rank in the RRF: the measured spread of one matter is 0.40–0.66, so a difference
# under 0.02 says nothing about relevance, and the order inside it (the database's) would otherwise outweigh recency.
TIE_SIMILARITY = 0.02
RULE_MIN_CHARS = 4       # a stored rule shorter than this (spacing and punctuation aside) says nothing

# The current request of the direct run (its [현재 요청] part), set by recall(): manage() checks a rule against it.
_REQUEST: ContextVar[str | None] = ContextVar("memory_current_request", default=None)
_RULE_NOISE = re.compile(r"[\s\"'“”‘’`「」『』·…,.!?()\[\]~\-:;]")

# Korean deictic / anaphoric cues that rely on the immediately preceding turns even when len >= 15.
_DEICTIC_RE = re.compile(
    r"(그거|그것|그건|그\s*회사|그\s*기업|그\s*안건|그\s*건|그\s*프로젝트|그\s*회의|그\s*사람|그\s*부분|"
    r"아까|방금|저번|이전|해당|위에서|앞서|직전)"
)
_FILLER_LINE = re.compile(r"^(네|예|응|ㅇㅇ|알겠어|알겠습니다|고마워|감사합니다|좋아|오케이|ok|확인)[.!?\s]*$", re.IGNORECASE)

GUIDE = (
    "[관련 과거 대화] 이 사용자와 예전에 나눈 대화 중 지금 요청과 관련 있어 보이는 기록이다 (오래된 것부터, 한국 시간).\n"
    "- 사용자의 이전 지시 · 선호 · 맡긴 업무를 이해하는 데 쓴다. 회사 데이터의 근거로 쓰지 않는다: 지금의 사실이 필요하면 담당 에이전트에게 다시 확인한다.\n"
    "- 지금 요청과 다르면 지금 요청을 따르고, 과거 지시끼리 다르면 더 최근 것을 따른다.\n"
    "- 이번 요청에 해당하는 지시(관점 · 형식 · 조건 · 기준)가 있으면 위임 · A2A 요청 문장에 그 내용을 직접 적어 맡긴다: 받는 쪽은 이 대화를 보지 못한다.\n"
    "- 관련이 없으면 무시한다."
)

PREFERENCES_GUIDE = (
    "[사용자 지시 · 선호] 이 사용자가 저장해 둔 상시 지시와 선호다 (manage_user_preferences로 저장 · 변경 · 취소된 최신 상태, # 뒤는 id).\n"
    "- 현재 요청에 특별히 반대되는 지시가 없는 한 항상 따른다.\n"
    "- 위임 · A2A 요청 시 받는 에이전트는 이 목록을 보지 못하므로, 이번 업무에 해당하는 관점 · 형식 · 조건을 요청 문장에 직접 적어 전달한다.\n"
    "- 사용자가 바꾸거나 취소하라고 하면 manage_user_preferences로 그 id를 바꾸거나 취소한다."
)


def enabled() -> bool:
    return os.environ.get("MEMORY_ENABLED", "1").strip().lower() not in ("0", "off", "false", "no")


def min_similarity(*, episodic_only: bool = False) -> float:
    raw = os.environ.get("MEMORY_MIN_SIMILARITY", "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return DEFAULT_EPISODIC_SIMILARITY if episodic_only else DEFAULT_MIN_SIMILARITY


def recency_weight() -> float:
    """MEMORY_RECENCY_WEIGHT: the recency list's weight in the RRF (default DEFAULT_RECENCY_WEIGHT, 0 = off)."""
    raw = os.environ.get("MEMORY_RECENCY_WEIGHT", "").strip()
    if not raw:
        return DEFAULT_RECENCY_WEIGHT
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_RECENCY_WEIGHT


def _rule_text(text: str) -> str:
    return _RULE_NOISE.sub("", text or "").lower()


def said_by_user(content: str, request: str) -> bool:
    """Whether `content` is the user's own words from `request` (spacing, quotes and punctuation aside)."""
    rule = _rule_text(content)
    return len(rule) >= RULE_MIN_CHARS and rule in _rule_text(request)


def split_request(request: str) -> tuple[str, str]:
    """(earlier turns the gateway attached, the current request)."""
    if CURRENT_MARK in request:
        head, current = request.rsplit(CURRENT_MARK, 1)
        return head.replace(HISTORY_MARK, "", 1).strip(), current.strip()
    return "", request.strip()


def expand_query(history: str, current: str) -> str:
    """Adds recent substantive user context when `current` is short or uses deictic references."""
    if not history:
        return current
    if len(current) >= SHORT_REQUEST and not _DEICTIC_RE.search(current):
        return current
    said = [line.split(":", 1)[1].strip() for line in history.splitlines() if line.startswith("사용자:")]
    substantive = [s for s in said if s and not _FILLER_LINE.match(s)]
    if not substantive:
        return current
    return f"{substantive[-1]}\n{current}"


def chunks(user_text: str, response: str, handoffs: list[dict[str, Any]]) -> list[str]:
    work = "; ".join(f"{h['tool']}: {(h.get('task') or h.get('request') or '')[:200]}" for h in handoffs)
    parts = [response[i:i + CHUNK_CHARS] for i in range(0, len(response), CHUNK_CHARS)] or [""]
    out = []
    for n, part in enumerate(parts):
        text = f"사용자: {user_text}\nAI{' (계속)' if n else ''}: {part}"
        if n == 0 and work:
            text += f"\n맡긴 일: {work}"
        out.append(text)
    return out


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


class SuperAgentMemory:
    def __init__(self, store: MemoryStore, embedder: MemoryEmbedder | None = None):
        self.store = store
        self._embedder = embedder    # None: the configured provider, read when used

    def embedder(self) -> MemoryEmbedder | None:
        return self._embedder if self._embedder is not None else memory_embedder()

    def user_key(self, run: RunContext) -> str | None:
        if run.principal is not None:
            return run.principal.email.strip().lower()
        return os.environ.get("MEMORY_ANONYMOUS_USER", "").strip().lower() or None

    def applies(self, run: RunContext) -> bool:
        configured = bool(self.store.meeting_store._dsn or os.environ.get("MEETINGS_DATABASE_URL"))
        return enabled() and configured and run.origin != "a2a" and self.user_key(run) is not None

    # ── remember ─────────────────────────────────────────────────────────────

    def remember(self, run: RunContext, request: str, response: str, handoffs: list[dict[str, Any]]) -> None:
        _, current = split_request(request)
        user = self.user_key(run) or ""
        pending = self.store.save_turn(
            run_id=run.run_id, agent=run.root_agent, user_key=user,
            user_text=current, response=response, handoffs=handoffs,
            chunks=chunks(current, response, handoffs),
        )
        if not pending:
            return

        embedder = self.embedder()
        if embedder is not None:
            try:
                vectors = embedder.embed_documents([text for _, text in pending])
                self.store.save_embeddings(embedder.name, zip((chunk_id for chunk_id, _ in pending), vectors))
            except EmbedUnavailable as e:  # kept without a vector: found by words until memory.reembed adds one
                log.warning("conversation memory: not embedded (%s)", e)

    # ── recall ───────────────────────────────────────────────────────────────

    def recall(self, run: RunContext, request: str, *, now: datetime | None = None) -> Recall:
        user = self.user_key(run) or ""
        history, current = split_request(request)
        _REQUEST.set(current)  # what manage_user_preferences may store in this run: the user's own words only
        query = expand_query(history, current)
        active_prefs = self.store.active_preferences(user, limit=MAX_PREFERENCES)
        # Tier 1 carries this user's standing rules: the episodic search may then be stricter (see DEFAULT_*).
        floor = min_similarity(episodic_only=bool(active_prefs))

        search: dict[str, Any] = {"mode": "keyword"}
        ranked: dict[int, dict[str, Any]] = {}

        def add(rows: list[dict[str, Any]], how: str) -> None:
            seen, rank, last = set(), 0, None
            for row in rows:
                if row["turn_id"] in seen:
                    continue
                seen.add(row["turn_id"])
                sim = float(row["similarity"])
                if last is None or last - sim > TIE_SIMILARITY:  # a tie shares its first member's rank (1, 2, 2, 4)
                    rank, last = len(seen), sim
                hit = ranked.setdefault(row["turn_id"], {**row, "score": 0.0, "matched_by": [], "similarity": None})
                hit["score"] += 1 / (RRF_K + rank)
                hit["matched_by"].append(how)
                if how == "meaning":
                    hit["similarity"] = round(float(row["similarity"]), 3)

        recent, skipped = squeeze(history), set()

        def fresh(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            """Leaves out the exchanges the request already carries (the gateway's recent turns)."""
            out = []
            for row in rows:
                said = squeeze(row["user_text"])
                if len(said) >= 4 and said[:300] in recent:
                    skipped.add(row["turn_id"])
                else:
                    out.append(row)
            return out

        embedder = self.embedder()
        if embedder is None:
            search["note"] = "임베딩 모델이 설정되지 않아 낱말로만 찾았습니다."
        else:
            try:
                vector = embedder.embed_query(query)
                add(fresh(self.store.by_meaning(user, embedder.name, vector, limit=CANDIDATES, floor=floor)), "meaning")
                search = {"mode": "meaning+keyword", "model": embedder.name, "min_similarity": floor}
            except EmbedUnavailable as e:
                search = {"mode": "keyword", "error": str(e)}
        add(fresh(self.store.by_words(user, query, limit=CANDIDATES, floor=WORD_FLOOR)), "keyword")

        weight = recency_weight()
        if weight:  # a third ranked list, newest first among the candidates the two searches found
            for n, hit in enumerate(sorted(ranked.values(), key=lambda h: h["created_at"], reverse=True), 1):
                hit["score"] += weight / (RRF_K + n)

        top = sorted(ranked.values(), key=lambda h: (-h["score"], -h["created_at"].timestamp()))[:MAX_TURNS]
        top.sort(key=lambda h: h["created_at"])
        memories = [{
            "turn": h["turn_id"],
            "at": h["created_at"].astimezone(KST).strftime("%Y-%m-%d %H:%M"),
            "request": h["user_text"],
            "response": _clip(h["response"], PROMPT_CHARS),
            "handoffs": [f"{x['tool']}: {_clip(x.get('task') or x.get('request') or '', 120)}" for x in h["handoffs"]],
            "similarity": h["similarity"],
            "matched_by": h["matched_by"],
        } for h in top]

        preferences = [_preference_out(p) for p in active_prefs]

        sections: list[str] = []
        if memories:
            lines = [GUIDE]
            for n, m in enumerate(memories, 1):
                lines.append(f"{n}) {m['at']} 사용자: {m['request']}")
                lines.append(f"   응답 요지: {m['response']}")
                if m["handoffs"]:
                    lines.append(f"   맡긴 일: {' / '.join(m['handoffs'])}")
            sections.append("\n".join(lines))
        if preferences:
            lines = [PREFERENCES_GUIDE]
            for p in preferences:
                lines.append(f"#{p['id']} [{p['topic']}] {p['content']}")
            sections.append("\n".join(lines))

        context = "\n\n".join(sections)
        return Recall(context, {
            "query": query,
            "search": search,
            "memories": memories,
            "preferences": preferences,
            "skipped_recent": len(skipped),
        })

    # ── standing instructions & preferences, at the user's request (manage_user_preferences) ─────────────────

    ACTIONS = ("list", "add", "revoke")

    def manage(self, run: RunContext | None, action: str, *, topic: str | None = None, content: str | None = None,
               category: str = "instruction", replaces_id: int | None = None,
               preference_id: int | None = None) -> dict[str, Any]:
        """The run's user's standing rules: list, add (the user's own words from this request; a rule of the same
        topic, or `replaces_id`, is replaced) or revoke one by id. Whose rules: the run's principal, never an
        argument. Not over A2A, not for an unknown user."""
        if action not in self.ACTIONS:
            return {"error": f"action은 {', '.join(self.ACTIONS)} 중 하나입니다."}
        if run is None or not self.applies(run):
            return {"error": "이 요청 경로에서는 사용자 지시를 저장하거나 바꿀 수 없습니다 (로그인한 사용자와의 직접 대화에서만)."}
        user = self.user_key(run) or ""
        if action == "add":
            topic, content = " ".join((topic or "").split())[:80], " ".join((content or "").split())[:300]
            if not topic or not content:
                return {"error": "topic(짧은 분류명)과 content(사용자가 한 말)가 필요합니다."}
            request = _REQUEST.get()
            if not request or not said_by_user(content, request):
                return {"error": "content에는 사용자가 이번 요청에서 직접 한 말을 그대로 옮겨야 합니다. "
                                 "설명을 덧붙이거나 바꿔 쓴 문장, 사용자가 말하지 않은 지시는 저장하지 않습니다.",
                        "preferences": self.preferences(user)}
            applied = self.store.apply_preference_actions(user, [PreferenceAction(
                "upsert", category if category in CATEGORIES else "instruction", topic, content, replaces_id)])
            out: dict[str, Any] = {"saved": applied[0] if applied else None}
            if not applied:
                out["note"] = "같은 지시가 이미 저장되어 있습니다."
            return out | {"preferences": self.preferences(user)}
        if action == "revoke":
            if preference_id is None:
                return {"error": "취소할 지시의 id(preference_id)가 필요합니다. 먼저 list로 확인합니다.", "preferences": self.preferences(user)}
            gone = self.store.revoke_preference(user, int(preference_id))
            if gone is None:
                return {"error": f"#{preference_id}는 이 사용자의 저장된 지시가 아닙니다.", "preferences": self.preferences(user)}
            return {"revoked": dict(gone), "preferences": self.preferences(user)}
        return {"preferences": self.preferences(user)}

    def preferences(self, user: str) -> list[dict[str, Any]]:
        return [_preference_out(p) for p in self.store.active_preferences(user, limit=MAX_PREFERENCES)]


def _preference_out(p: dict[str, Any]) -> dict[str, Any]:
    return {"id": p["id"], "category": p["category"], "topic": p["topic"], "content": p["content"],
            "updated_at": p["updated_at"].astimezone(KST).strftime("%Y-%m-%d %H:%M")}
