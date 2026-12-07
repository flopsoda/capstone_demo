"""SuperAgentMemory — a Super Agent's 2-tier long-term memory of its direct conversations (runtime.memory.ConversationMemory).

    Tier 1 (Standing preferences / instructions, mem_preferences):
        Extracted after a direct run (extractor.py) and updated/revoked cleanly when the user changes a rule.
        Always injected on direct recall regardless of topic overlap so standing rules are never missed.

    Tier 2 (Episodic turns, mem_turns · mem_chunks · mem_embeddings):
        Each direct exchange (current request, answer, handoffs) kept once per run_id, split into chunks and
        embedded. Recalled by meaning (pgvector) + words (pg_trgm), fused by RRF with recency decay, with
        context expansion for short or deictic requests ("그 회사", "아까", ...). Exchanges already carried
        in the gateway's [이전 대화] are skipped.

Whose memory: the principal's email (the gateway signs it). A run without one is not remembered, except for a
local demo that names a user (MEMORY_ANONYMOUS_USER). A2A runs are neither recalled nor remembered.
MEMORY_ENABLED=0 turns the memory off.
"""

from __future__ import annotations

import logging
import math
import os
import re
from datetime import datetime, timezone
from typing import Any

from ....runtime.events import RunContext
from ....runtime.memory import Recall
from ..meeting_store import KST
from ..news.embed import EmbedUnavailable
from ..news.store import squeeze
from .embedding import MemoryEmbedder, memory_embedder
from .extractor import PreferenceExtractor, preference_extractor
from .store import MemoryStore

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
# When Tier-1 preference extraction is off, the floor stays at 0.30 so standing instructions can still surface;
# when Tier-1 handles standing instructions separately, the episodic floor rises to 0.36 to cut unrelated noise.
DEFAULT_MIN_SIMILARITY = 0.30
DEFAULT_EPISODIC_SIMILARITY = 0.36
DEFAULT_RECENCY_DAYS = 30.0  # gentle recency decay scale for episodic RRF (0 disables decay)
WORD_FLOOR = 0.30        # pg_trgm word_similarity floor of a word hit
RRF_K = 60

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
    "[사용자 지시 · 선호] 이 사용자가 이전 대화에서 지정한 상시 지시와 선호다 (변경 · 철회가 반영된 최신 상태).\n"
    "- 현재 요청에 특별히 반대되는 지시가 없는 한 항상 따른다.\n"
    "- 위임 · A2A 요청 시 받는 에이전트는 이 목록을 보지 못하므로, 이번 업무에 해당하는 관점 · 형식 · 조건을 요청 문장에 직접 적어 전달한다."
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


def recency_days() -> float:
    raw = os.environ.get("MEMORY_RECENCY_DAYS", "").strip()
    if not raw:
        return DEFAULT_RECENCY_DAYS
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_RECENCY_DAYS


def recency_weight(created_at: datetime, now: datetime, scale_days: float) -> float:
    """Gentle decay in [0.5, 1.0]: brand-new = 1.0, decays smoothly with age while never zeroing old hits."""
    if scale_days <= 0:
        return 1.0
    age_days = max(0.0, (now - created_at).total_seconds() / 86400.0)
    return 0.5 + 0.5 * math.exp(-age_days / scale_days)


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
    def __init__(
        self,
        store: MemoryStore,
        embedder: MemoryEmbedder | None = None,
        extractor: PreferenceExtractor | None = None,
    ):
        self.store = store
        self._embedder = embedder    # None: the configured provider, read when used
        self._extractor = extractor  # None: the configured extractor, read when used

    def embedder(self) -> MemoryEmbedder | None:
        return self._embedder if self._embedder is not None else memory_embedder()

    def extractor(self) -> PreferenceExtractor | None:
        return self._extractor if self._extractor is not None else preference_extractor()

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

        extractor = self.extractor()
        if extractor is not None:
            try:
                existing = self.store.active_preferences(user, limit=MAX_PREFERENCES)
                actions = extractor.extract(current, response, existing)
                if actions:
                    turn_id = self.store.turn_id_for_run(run.run_id)
                    self.store.apply_preference_actions(user, actions, source_turn_id=turn_id)
            except Exception as e:  # extraction failure never loses the saved episodic turn
                log.warning("conversation memory: preference extraction skipped (%s)", e)

    # ── recall ───────────────────────────────────────────────────────────────

    def recall(self, run: RunContext, request: str, *, now: datetime | None = None) -> Recall:
        user = self.user_key(run) or ""
        history, current = split_request(request)
        query = expand_query(history, current)
        now = now or datetime.now(timezone.utc)
        scale_days = recency_days()
        has_tier1 = self.extractor() is not None
        floor = min_similarity(episodic_only=has_tier1)

        search: dict[str, Any] = {"mode": "keyword"}
        ranked: dict[int, dict[str, Any]] = {}

        def add(rows: list[dict[str, Any]], how: str) -> None:
            seen = set()
            for row in rows:
                if row["turn_id"] in seen:
                    continue
                seen.add(row["turn_id"])
                hit = ranked.setdefault(row["turn_id"], {**row, "score": 0.0, "matched_by": [], "similarity": None})
                hit["score"] += 1 / (RRF_K + len(seen))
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

        for hit in ranked.values():
            hit["score"] *= recency_weight(hit["created_at"], now, scale_days)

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

        active_prefs = self.store.active_preferences(user, limit=MAX_PREFERENCES)
        preferences = [{
            "id": p["id"],
            "category": p["category"],
            "topic": p["topic"],
            "content": p["content"],
            "updated_at": p["updated_at"].astimezone(KST).strftime("%Y-%m-%d %H:%M"),
        } for p in active_prefs]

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
            for n, p in enumerate(preferences, 1):
                lines.append(f"{n}) [{p['topic']}] {p['content']}")
            sections.append("\n".join(lines))

        context = "\n\n".join(sections)
        return Recall(context, {
            "query": query,
            "search": search,
            "memories": memories,
            "preferences": preferences,
            "skipped_recent": len(skipped),
        })
