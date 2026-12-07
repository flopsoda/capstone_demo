"""Semantic indexing and pgvector search for finalized meeting minutes.

    meeting_embedder()   the configured provider: MEETING_EMBED_PROVIDER = none (default) | ollama | openai, with
                         MEETING_EMBED_MODEL / MEETING_EMBED_URL / MEETING_EMBED_API_KEY. It does not follow the
                         conversation memory's MEMORY_EMBED_*: meeting records leave the deployment only when this is
                         set on purpose, and an external provider (openai) never receives a meeting above 사내 (2).
    meeting_document()   the one text a meeting is embedded as (title, topics, summary, decisions, open issues,
                         action items): the stored content_hash is of this text, so a vector is stale only when the
                         minutes' content changed.
    embed_pending()      the background pass (jobs.py, every MEETING_EMBED_INTERVAL seconds): embeds the finalized
                         meetings whose vector is missing or stale. A search never embeds a meeting — only its query —
                         so a meeting without a vector yet is found by its words.
    search_by_meaning()  cosine search restricted in SQL to the finalized meetings the viewer may see.

CLI to backfill / re-embed every finalized meeting of a system schema:
    python -m app.library.workflows.meeting_embeddings --schema grp
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from datetime import date
from functools import lru_cache
from typing import Any

from .meeting_store import VISIBLE, MeetingStore, Viewer
from .memory.embedding import DEFAULT_OLLAMA_MODEL, DEFAULT_OLLAMA_URL, DEFAULT_OPENAI_MODEL, DEFAULT_OPENAI_URL, MemoryEmbedder, OllamaMemoryEmbedder, OpenAIEmbedder
from .news.embed import EmbedUnavailable
from .news.store import _vector

log = logging.getLogger("agents")

DEFAULT_MIN_SIMILARITY = 0.34
SEMANTIC_MARGIN = 0.08
BATCH = 8                       # meetings per embedding request
PASS_LIMIT = 64                 # meetings one background pass embeds at most
EXTERNAL_MAX_CLASSIFICATION = 2  # an external provider gets 공개 (1) and 사내 (2) meetings only


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


@lru_cache(maxsize=8)
def _embedder(provider: str, model: str, url: str, key: str) -> MemoryEmbedder:
    # One object per configuration, so the provider's "down: retry later" pause holds across calls.
    if provider == "ollama":
        return OllamaMemoryEmbedder(model or DEFAULT_OLLAMA_MODEL, url or DEFAULT_OLLAMA_URL)
    return OpenAIEmbedder(model or DEFAULT_OPENAI_MODEL, key, url or DEFAULT_OPENAI_URL)


def meeting_embedder() -> MemoryEmbedder | None:
    """The configured provider for meetings, or None (the default): meeting search then runs by words only."""
    provider = (_env("MEETING_EMBED_PROVIDER") or "none").lower()
    if provider in ("none", "off", "0", "false"):
        return None
    if provider not in ("ollama", "openai"):
        log.warning("MEETING_EMBED_PROVIDER must be none, ollama or openai, got %r: meeting search runs by words", provider)
        return None
    key = _env("MEETING_EMBED_API_KEY")
    if provider == "openai" and not key:
        return None
    return _embedder(provider, _env("MEETING_EMBED_MODEL"), _env("MEETING_EMBED_URL"), key)


def max_classification(embedder: MemoryEmbedder) -> int:
    """The highest classification a provider may receive: an external one stops at 사내."""
    return EXTERNAL_MAX_CLASSIFICATION if isinstance(embedder, OpenAIEmbedder) else 4


def min_similarity() -> float:
    raw = _env("MEETING_MIN_SIMILARITY")
    if not raw:
        return DEFAULT_MIN_SIMILARITY
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_MIN_SIMILARITY


def meeting_document(meeting: dict[str, Any]) -> str:
    """Plain searchable text of one meeting's finalized minutes (speakers and action-item status left out: a status
    change is not new content)."""
    lines: list[str] = [f"제목: {meeting['title']}"]
    if meeting.get("topics"):
        lines.append(f"주제: {', '.join(meeting['topics'])}")
    if meeting.get("summary"):
        lines.append(f"요약: {meeting['summary']}")
    if meeting.get("decisions"):
        lines.append("결정사항:\n" + "\n".join(
            f"- {d['statement']}" + (f" (근거: {d['rationale']})" if d.get("rationale") else "") for d in meeting["decisions"]))
    if meeting.get("open_issues"):
        lines.append("미결 쟁점:\n" + "\n".join(f"- {i}" for i in meeting["open_issues"]))
    if meeting.get("action_items"):
        lines.append("Action Items:\n" + "\n".join(f"- {a}" for a in meeting["action_items"]))
    return "\n".join(lines)[:4000]


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _documents(store: MeetingStore, max_class: int) -> dict[int, str]:
    """{meeting db id: its document} for every finalized meeting up to `max_class`."""
    with store.connect() as conn:
        meetings = conn.execute(
            """SELECT m.id, m.title, m.topics, mi.summary FROM meetings m JOIN minutes mi ON mi.meeting_id = m.id
               WHERE mi.status = 'final' AND m.classification <= %s ORDER BY m.id""", (max_class,)).fetchall()
        ids = [m["id"] for m in meetings]
        decisions = conn.execute(
            """SELECT meeting_id, kind, statement, rationale, resolved_by_id FROM decisions
               WHERE meeting_id = ANY(%s::bigint[]) ORDER BY meeting_id, seq""", (ids,)).fetchall()
        items = conn.execute(
            "SELECT meeting_id, text FROM action_items WHERE meeting_id = ANY(%s::bigint[]) ORDER BY meeting_id, id", (ids,)).fetchall()
    out = {}
    for m in meetings:
        own = [d for d in decisions if d["meeting_id"] == m["id"]]
        out[m["id"]] = meeting_document({
            "title": m["title"], "topics": list(m["topics"] or []), "summary": m["summary"],
            "decisions": [d for d in own if d["kind"] != "issue"],
            "open_issues": [d["statement"] for d in own if d["kind"] == "issue" and d["resolved_by_id"] is None],
            "action_items": [a["text"] for a in items if a["meeting_id"] == m["id"]],
        })
    return out


def embed_pending(store: MeetingStore, embedder: MemoryEmbedder | None = None, *, limit: int = PASS_LIMIT) -> dict[str, Any]:
    """One background pass: vectors for the finalized meetings that lack a current one (at most `limit`), and none
    for a meeting the provider may not receive (its classification was raised). Never raises for the provider."""
    emb = embedder if embedder is not None else meeting_embedder()
    if emb is None:
        return {}
    max_class = max_classification(emb)
    docs = _documents(store, max_class)
    with store.connect() as conn:
        removed = conn.execute(
            """DELETE FROM meeting_embeddings e USING meetings m WHERE m.id = e.meeting_id AND e.model = %s
               AND m.classification > %s RETURNING e.meeting_id""", (emb.name, max_class)).fetchall()
        stamps = {r["meeting_id"]: r["content_hash"] for r in conn.execute(
            "SELECT meeting_id, content_hash FROM meeting_embeddings WHERE model = %s", (emb.name,))}
    stale = [mid for mid, text in docs.items() if stamps.get(mid) != content_hash(text)]
    todo, done = stale[:limit], 0
    out: dict[str, Any] = {"model": emb.name}
    try:
        for i in range(0, len(todo), BATCH):
            batch = todo[i:i + BATCH]
            vectors = emb.embed_documents([docs[mid] for mid in batch])
            with store.connect() as conn:
                for mid, vec in zip(batch, vectors):
                    conn.execute(
                        """INSERT INTO meeting_embeddings (meeting_id, model, content_hash, embedding) VALUES (%s, %s, %s, %s::vector)
                           ON CONFLICT (meeting_id, model)
                           DO UPDATE SET content_hash = EXCLUDED.content_hash, embedding = EXCLUDED.embedding, embedded_at = now()""",
                        (mid, emb.name, content_hash(docs[mid]), _vector(vec)))
            done += len(batch)
    except EmbedUnavailable as e:  # the next pass tries again
        out["error"] = str(e)
    return out | {"embedded": done, "pending": len(stale) - done, "removed": len(removed)}


def search_by_meaning(
    store: MeetingStore,
    viewer: Viewer,
    model: str,
    vector: list[float],
    *,
    date_from: date | None,
    date_to: date | None,
    limit: int,
    floor: float,
) -> list[dict[str, Any]]:
    """Cosine similarity search restricted in SQL to finalized meetings the viewer may see."""
    params = {
        **viewer.scope(),
        "model": model,
        "v": _vector(vector),
        "date_from": date_from,
        "date_to": date_to,
        "floor": floor,
        "limit": limit,
    }
    with store.connect() as conn:
        rows = conn.execute(
            f"""SELECT m.code AS id, 1 - (e.embedding <=> %(v)s::vector) AS similarity
                FROM meeting_embeddings e
                JOIN meetings m ON m.id = e.meeting_id
                JOIN minutes mi ON mi.meeting_id = m.id
                WHERE {VISIBLE}
                  AND mi.status = 'final'
                  AND e.model = %(model)s
                  AND (%(date_from)s::date IS NULL OR (m.starts_at AT TIME ZONE 'Asia/Seoul')::date >= %(date_from)s)
                  AND (%(date_to)s::date IS NULL OR (m.starts_at AT TIME ZONE 'Asia/Seoul')::date <= %(date_to)s)
                  AND 1 - (e.embedding <=> %(v)s::vector) >= %(floor)s
                ORDER BY e.embedding <=> %(v)s::vector
                LIMIT %(limit)s""",
            params,
        ).fetchall()
    return [{"id": r["id"], "similarity": float(r["similarity"])} for r in rows]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Embed finalized meetings for semantic retrieval.")
    parser.add_argument("--schema", required=True, help="the system's schema (grp | kelec)")
    args = parser.parse_args(argv)
    emb = meeting_embedder()
    if emb is None:
        raise SystemExit("no embedding model is configured (MEETING_EMBED_PROVIDER, MEETING_EMBED_*)")
    store, total = MeetingStore(args.schema), {"embedded": 0, "removed": 0}
    while True:
        out = embed_pending(store, emb, limit=PASS_LIMIT)
        total = {"embedded": total["embedded"] + out.get("embedded", 0), "removed": total["removed"] + out.get("removed", 0)}
        if out.get("error") or not out.get("pending") or not out.get("embedded"):
            break
    print(json.dumps({"model": emb.name, **total, "pending": out.get("pending", 0), **({"error": out["error"]} if out.get("error") else {})}))


if __name__ == "__main__":
    main()
