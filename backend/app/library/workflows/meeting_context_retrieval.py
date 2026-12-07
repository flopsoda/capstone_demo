"""Meeting context retrieval — implementation workflow behind the
run_meeting_context_retrieval Tool (app/library/tools/).

Reads the meetings the viewer may see from the system's meeting store (only meetings
whose minutes are final, unless one meeting is asked for by id), scores each against
the request and returns the decisions, open issues and open Action Items of the matches.
Each decision carries the statement it came from ('[00:41] 김민수 (CEO)'), the later decision
that replaced it, and the premises it rests on with what has shaken them since (decision_watch.py).
The Meeting Agent never touches the store directly; the tool is the boundary.
This module is not agent-visible and has no LangChain dependency.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from .compliance import clock
from .meeting_embeddings import (
    SEMANTIC_MARGIN,
    ensure_meeting_embeddings,
    meeting_embedder,
    min_similarity as meeting_min_similarity,
    search_by_meaning,
)
from .meeting_store import OPEN_STATUSES, OWNER_LABEL, PERSON_LABEL, VISIBLE, MeetingStore, Viewer, decision_ref, kst_date, parse_date, time_label, today_kst
from .memory.embedding import MemoryEmbedder
from .news.embed import EmbedUnavailable

_RRF_K = 60


_MIN_TOKEN_LEN = 2
# A meeting needs at least one topic hit (3) or title + statement hits to count.
_MIN_SCORE = 3
# Filler words that appear in almost any request and carry no topic signal.
_STOPWORDS = {
    "관련", "관련해", "관련된", "대한", "대해", "지난", "최근", "회의", "전략회의",
    "회의록", "기록", "결정", "결정한", "결정사항", "기준", "확인", "확인되지", "않은",
    "아직", "찾아줘", "찾아", "조회", "정리", "미완료", "및", "그리고",
    "item", "items", "action", "open", "meeting", "meetings",
}


def _terms(query: str, topics: list[str]) -> set[str]:
    """Search terms from the query and topic hints.

    Korean particles are stripped crudely by also adding each token's prefixes
    (뉴로엣지의 → 뉴로엣지, 인수와 → 인수). Single characters are ignored.
    """
    out: set[str] = set()
    for raw in re.findall(r"[0-9A-Za-z가-힣&.\-]+", f"{query} {' '.join(topics)}".lower()):
        if len(raw) < _MIN_TOKEN_LEN or raw in _STOPWORDS:
            continue
        out.add(raw)
        for n in range(_MIN_TOKEN_LEN, len(raw)):
            prefix = raw[:n]
            if prefix not in _STOPWORDS:
                out.add(prefix)
    return out


def _hit(text: str, terms: set[str]) -> bool:
    text = text.lower()
    return any(t in text for t in terms)


def score_meeting(meeting: dict[str, Any], query: str, topics: list[str]) -> int:
    """Keyword overlap score. Topic hits weigh most, then title, then statements."""
    terms = _terms(query, topics)
    score = 0
    for topic in meeting["topics"]:
        t = topic.lower()
        if t in terms or _hit(t, terms):
            score += 3
    if _hit(meeting["title"], terms):
        score += 2
    for d in meeting["decisions"]:
        if _hit(d["statement"], terms):
            score += 1
    return score


def cite(row: dict[str, Any]) -> str | None:
    """The statement a record came from, as the transcript shows it: '[00:41] 김민수 (CEO)'."""
    if row.get("start_s") is None:
        return None
    return f"[{clock(row['start_s'])}] {row['said_by']}"


def _load(store: MeetingStore, viewer: Viewer, *, meeting_id: str | None, date_from: date | None,
          date_to: date | None, today: date) -> list[dict[str, Any]]:
    """Visible meetings in the store's own shape, with decisions, open issues and open items."""
    params = {**viewer.scope(), "code": meeting_id, "date_from": date_from, "date_to": date_to, "today": today}
    with store.connect() as conn:
        meetings = conn.execute(
            f"""SELECT m.id, m.code, m.starts_at, m.ends_at, m.title, m.topics, m.classification, mi.status AS minutes_status, mi.summary
                FROM meetings m JOIN minutes mi ON mi.meeting_id = m.id
                WHERE {VISIBLE}
                  AND (mi.status = 'final' OR m.code = %(code)s)
                  AND (%(code)s::text IS NULL OR m.code = %(code)s)
                  AND (%(date_from)s::date IS NULL OR (m.starts_at AT TIME ZONE 'Asia/Seoul')::date >= %(date_from)s)
                  AND (%(date_to)s::date IS NULL OR (m.starts_at AT TIME ZONE 'Asia/Seoul')::date <= %(date_to)s)""",
            params,
        ).fetchall()
        ids = [m["id"] for m in meetings]
        decisions = conn.execute(
            f"""SELECT d.id, d.meeting_id, d.seq, d.kind, d.statement, d.rationale, d.outcome, d.resolved_by_id,
                       coalesce({PERSON_LABEL}, d.speaker_label) AS speaker, s.start_s, s.speaker_label AS said_by,
                       (SELECT m2.code || '-D' || n.seq FROM decisions n JOIN meetings m2 ON m2.id = n.meeting_id
                        WHERE n.supersedes_id = d.id ORDER BY m2.starts_at DESC LIMIT 1) AS superseded_by
                FROM decisions d LEFT JOIN people p ON p.id = d.speaker_id
                LEFT JOIN transcript_segments s ON s.transcript_id = d.source_transcript_id AND s.seq = d.source_seq
                WHERE d.meeting_id = ANY(%(ids)s::bigint[]) ORDER BY d.meeting_id, d.seq""",
            {"ids": ids},
        ).fetchall()
        premises = conn.execute(
            f"""SELECT dp.id, dp.decision_id, dp.kind, dp.statement, dp.review_when, dp.due_date, dp.status, dp.watch,
                       coalesce({PERSON_LABEL}, dp.speaker_label) AS speaker, s.start_s, s.speaker_label AS said_by
                FROM decision_premises dp JOIN decisions d ON d.id = dp.decision_id LEFT JOIN people p ON p.id = dp.speaker_id
                LEFT JOIN transcript_segments s ON s.transcript_id = dp.source_transcript_id AND s.seq = dp.source_seq
                WHERE d.meeting_id = ANY(%(ids)s::bigint[]) ORDER BY dp.decision_id, dp.seq""",
            {"ids": ids},
        ).fetchall()
        signals = conn.execute(
            """SELECT ps.id, ps.premise_id, ps.effect, ps.reason, ps.judged, ps.status, ps.headline, ps.source_name, ps.source_date
               FROM premise_signals ps WHERE ps.premise_id = ANY(%(ids)s::bigint[]) AND ps.effect <> 'none' AND ps.status <> 'dismissed'
               ORDER BY ps.premise_id, ps.created_at DESC""",
            {"ids": [p["id"] for p in premises]},
        ).fetchall()
        items = conn.execute(
            f"""SELECT a.meeting_id, a.code, a.text, {OWNER_LABEL} AS owner, a.due_date, a.status,
                       CASE WHEN a.due_date < %(today)s THEN %(today)s - a.due_date ELSE 0 END AS overdue_days
                FROM action_items a LEFT JOIN people p ON p.id = a.owner_person_id LEFT JOIN org_units u ON u.id = a.owner_unit_id
                WHERE a.meeting_id = ANY(%(ids)s::bigint[]) AND a.status = ANY(%(open)s) ORDER BY a.meeting_id, a.id""",
            {"ids": ids, "today": today, "open": list(OPEN_STATUSES)},
        ).fetchall()
    def premise(p: dict[str, Any]) -> dict[str, Any]:
        out = {"kind": p["kind"], "statement": p["statement"], "status": p["status"]}
        out |= {k: v for k, v in (("review_when", p["review_when"]), ("due", p["due_date"].isoformat() if p["due_date"] else None),
                                  ("speaker", p["speaker"]), ("source", cite(p)), ("watch", list(p["watch"]))) if v}
        found = [{"id": f"SIG-{s['id']}", "effect": s["effect"], "reason": s["reason"], "judged": s["judged"], "status": s["status"],
                  "headline": s["headline"], "source": s["source_name"], "date": s["source_date"].isoformat() if s["source_date"] else None}
                 for s in signals if s["premise_id"] == p["id"]]
        return out | ({"signals": found} if found else {})

    def decision(d: dict[str, Any], code: str) -> dict[str, Any]:
        out = {"ref": decision_ref(code, d["seq"]), "kind": d["kind"], "speaker": d["speaker"], "statement": d["statement"]}
        out |= {k: v for k, v in (("rationale", d["rationale"]), ("outcome", d["outcome"]), ("source", cite(d)),
                                  ("superseded_by", d["superseded_by"])) if v}
        rests_on = [premise(p) for p in premises if p["decision_id"] == d["id"]]
        return out | ({"premises": rests_on} if rests_on else {})

    out = []
    for m in meetings:
        own = [d for d in decisions if d["meeting_id"] == m["id"]]
        out.append({
            "_db_id": m["id"],
            "id": m["code"],
            "date": kst_date(m["starts_at"]),
            "time": time_label(m["starts_at"], m["ends_at"]),
            "title": m["title"],
            "status": m["minutes_status"],
            "classification": m["classification"],
            "topics": list(m["topics"]),
            "summary": m["summary"],
            "decisions": [decision(d, m["code"]) for d in own if d["kind"] != "issue"],
            "open_issues": [
                {"ref": decision_ref(m["code"], d["seq"]), "statement": d["statement"]}
                for d in own if d["kind"] == "issue" and d["resolved_by_id"] is None
            ],
            "open_action_items": [
                {"id": a["code"], "text": a["text"], "owner": a["owner"], "due": a["due_date"].isoformat() if a["due_date"] else None,
                 "status": a["status"], "overdue_days": a["overdue_days"]}
                for a in items if a["meeting_id"] == m["id"]
            ],
        })
    return out


def _public(meeting: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in meeting.items() if k != "_db_id"}


def visible_meetings(store: MeetingStore, viewer: Viewer, *, meeting_id: str | None = None,
                     today: date | None = None) -> list[dict[str, Any]]:
    """Every meeting the viewer may see, in the shape below and unscored: final minutes (or the one asked for by id)."""
    return [_public(m) for m in _load(store, viewer, meeting_id=meeting_id, date_from=None, date_to=None, today=today or today_kst())]


def retrieve_meeting_context(
    query: str,
    topics: list[str] | None = None,
    *,
    store: MeetingStore,
    viewer: Viewer,
    meeting_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 3,
    today: date | None = None,
    embedder: MemoryEmbedder | None = None,
    use_semantic: bool = True,
) -> dict[str, Any]:
    """The store is the system's own (bound by its Tool); `viewer` is who asks.
    Meetings the viewer may not see are never loaded, so they cannot match.
    Combines keyword scoring with pgvector semantic search via RRF when an embedding model is configured;
    falls back cleanly to keyword-only search when embeddings are off or unavailable."""
    topics = topics or []
    try:
        start, end = parse_date(date_from), parse_date(date_to)
    except ValueError:
        return {"query": query, "topics": topics, "matched": 0, "meetings": [], "error": "날짜는 YYYY-MM-DD 형식이어야 합니다."}
    meetings = _load(store, viewer, meeting_id=meeting_id, date_from=start, date_to=end, today=today or today_kst())
    if meeting_id:
        matches = [_public(m) for m in meetings[:1]]  # asked by id: no scoring, drafts included
        return {"query": query, "topics": topics, "matched": len(matches), "meetings": matches}

    # 1. Keyword ranking (existing deterministic scorer)
    kw_ranked = sorted(
        ((score_meeting(m, query, topics), m) for m in meetings),
        key=lambda pair: (-pair[0], pair[1]["date"]),
    )
    best_kw = kw_ranked[0][0] if kw_ranked else 0
    kw_threshold = max(_MIN_SCORE, best_kw // 2)
    kw_hits = [m for s, m in kw_ranked if s >= kw_threshold]

    # 2. Semantic ranking (pgvector cosine over finalized visible meetings)
    emb = (embedder if embedder is not None else meeting_embedder()) if use_semantic else None
    search_text = f"{query} {' '.join(topics)}".strip()
    sem_hits: list[dict[str, Any]] = []
    search_meta: dict[str, Any] = {"mode": "keyword", "keyword_hits": len(kw_hits)}

    if emb is not None and search_text and meetings:
        floor = meeting_min_similarity()
        try:
            embedded_now = ensure_meeting_embeddings(store, meetings, emb)
            q_vec = emb.embed_query(search_text)
            raw_sem = search_by_meaning(
                store, viewer, emb.name, q_vec,
                date_from=start, date_to=end, limit=max(limit * 3, 10), floor=floor,
            )
            best_sem = raw_sem[0]["similarity"] if raw_sem else 0.0
            sem_threshold = max(floor, best_sem - SEMANTIC_MARGIN)
            sem_hits = [r for r in raw_sem if r["similarity"] >= sem_threshold]
            search_meta = {
                "mode": "hybrid",
                "model": emb.name,
                "min_similarity": floor,
                "keyword_hits": len(kw_hits),
                "semantic_hits": len(sem_hits),
                "embedded_now": embedded_now,
            }
        except EmbedUnavailable as e:
            search_meta = {"mode": "keyword", "keyword_hits": len(kw_hits), "error": str(e)}

    # 3. Fuse rankings (RRF when semantic search ran; otherwise pure keyword order)
    if search_meta["mode"] != "hybrid":
        matches = [_public(m) for m in kw_hits[:limit]]
    else:
        by_code = {m["id"]: m for m in meetings}
        fused: dict[str, dict[str, Any]] = {}
        for rank, m in enumerate(kw_hits, 1):
            entry = fused.setdefault(m["id"], {"meeting": m, "score": 0.0, "channels": []})
            entry["score"] += 1.0 / (_RRF_K + rank)
            entry["channels"].append("keyword")
        for rank, r in enumerate(sem_hits, 1):
            m = by_code.get(r["id"])
            if m is None:
                continue
            entry = fused.setdefault(m["id"], {"meeting": m, "score": 0.0, "channels": []})
            entry["score"] += 1.0 / (_RRF_K + rank)
            entry["channels"].append("semantic")

        ordered = sorted(fused.values(), key=lambda x: (-x["score"], x["meeting"]["date"]))
        if ordered:
            # If the top match is backed by both keyword and semantic, drop weak single-channel tail hits.
            best_score = ordered[0]["score"]
            has_consensus = len(ordered[0]["channels"]) == 2
            if has_consensus:
                ordered = [x for x in ordered if x["score"] >= best_score * 0.6]
        matches = [_public(x["meeting"]) for x in ordered[:limit]]

    return {"query": query, "topics": topics, "matched": len(matches), "meetings": matches, "search": search_meta}
