"""Semantic indexing and pgvector search for finalized meeting minutes.

Reuses the memory embedding provider configuration (OpenAI / Ollama / none), overridable with
MEETING_EMBED_PROVIDER / MEETING_EMBED_MODEL / MEETING_EMBED_API_KEY / MEETING_EMBED_URL.

CLI to backfill/re-embed all finalized meetings in a system schema:
    python -m app.library.workflows.meeting_embeddings --schema grp
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from datetime import date
from typing import Any

from .meeting_store import VISIBLE, MeetingStore, Viewer
from .memory.embedding import (
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
    DEFAULT_OPENAI_MODEL,
    DEFAULT_OPENAI_URL,
    MemoryEmbedder,
    OllamaMemoryEmbedder,
    OpenAIEmbedder,
)
from .news.embed import EmbedUnavailable
from .news.store import _vector

log = logging.getLogger("agents")

DEFAULT_MIN_SIMILARITY = 0.34
SEMANTIC_MARGIN = 0.08
MAX_LAZY_BATCH = 32


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def meeting_embedder() -> MemoryEmbedder | None:
    """Configured embedding provider for meetings, falling back to MEMORY_EMBED_* when MEETING_EMBED_* is unset."""
    provider = (_env("MEETING_EMBED_PROVIDER") or _env("MEMORY_EMBED_PROVIDER") or "openai").lower()
    if provider in ("none", "off", "0", "false"):
        return None
    if provider == "ollama":
        model = _env("MEETING_EMBED_MODEL") or _env("MEMORY_EMBED_MODEL") or DEFAULT_OLLAMA_MODEL
        url = _env("MEETING_EMBED_URL") or _env("MEMORY_EMBED_URL") or DEFAULT_OLLAMA_URL
        return OllamaMemoryEmbedder(model, url)
    if provider != "openai":
        raise ValueError(f"MEETING_EMBED_PROVIDER must be openai, ollama or none, got {provider!r}")
    key = _env("MEETING_EMBED_API_KEY") or _env("MEMORY_EMBED_API_KEY")
    if not key:
        return None
    model = _env("MEETING_EMBED_MODEL") or _env("MEMORY_EMBED_MODEL") or DEFAULT_OPENAI_MODEL
    url = _env("MEETING_EMBED_URL") or _env("MEMORY_EMBED_URL") or DEFAULT_OPENAI_URL
    return OpenAIEmbedder(model, key, url)


def min_similarity() -> float:
    raw = _env("MEETING_MIN_SIMILARITY")
    if not raw:
        return DEFAULT_MIN_SIMILARITY
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_MIN_SIMILARITY


def meeting_document(meeting: dict[str, Any]) -> str:
    """Plain searchable representation of one meeting's finalized minutes."""
    lines: list[str] = [f"제목: {meeting['title']}"]
    topics = meeting.get("topics") or []
    if topics:
        lines.append(f"주제: {', '.join(topics)}")
    if meeting.get("summary"):
        lines.append(f"요약: {meeting['summary']}")
    decisions = meeting.get("decisions") or []
    if decisions:
        parts = []
        for d in decisions:
            speaker = f"{d['speaker']}: " if d.get("speaker") else ""
            rationale = f" (근거: {d['rationale']})" if d.get("rationale") else ""
            parts.append(f"- {speaker}{d['statement']}{rationale}")
        lines.append("결정사항:\n" + "\n".join(parts))
    issues = meeting.get("open_issues") or []
    if issues:
        lines.append("미결 쟁점:\n" + "\n".join(f"- {i['statement']}" for i in issues))
    items = meeting.get("open_action_items") or []
    if items:
        lines.append("Action Items:\n" + "\n".join(f"- {a['text']}" for a in items))
    return "\n".join(lines)[:4000]


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _load_meeting_for_embedding(store: MeetingStore, meeting_db_id: int) -> dict[str, Any] | None:
    with store.connect() as conn:
        m = conn.execute(
            """SELECT m.id, m.title, m.topics, mi.summary, mi.status
               FROM meetings m JOIN minutes mi ON mi.meeting_id = m.id
               WHERE m.id = %s AND mi.status = 'final'""",
            (meeting_db_id,),
        ).fetchone()
        if m is None:
            return None
        decisions = conn.execute(
            "SELECT kind, coalesce(speaker_label, '') AS speaker, statement, rationale, resolved_by_id FROM decisions WHERE meeting_id = %s ORDER BY seq",
            (meeting_db_id,),
        ).fetchall()
        items = conn.execute(
            "SELECT text FROM action_items WHERE meeting_id = %s ORDER BY id",
            (meeting_db_id,),
        ).fetchall()
    return {
        "db_id": m["id"],
        "title": m["title"],
        "topics": list(m["topics"] or []),
        "summary": m["summary"],
        "decisions": [d for d in decisions if d["kind"] != "issue"],
        "open_issues": [d for d in decisions if d["kind"] == "issue" and d["resolved_by_id"] is None],
        "open_action_items": items,
    }


def ensure_meeting_embeddings(
    store: MeetingStore,
    meetings: list[dict[str, Any]],
    embedder: MemoryEmbedder,
    *,
    max_batch: int = MAX_LAZY_BATCH,
) -> int:
    """Embeds any finalized meeting in `meetings` lacking a fresh vector for `embedder.name`."""
    candidates = [m for m in meetings if m.get("status") == "final" and m.get("_db_id") is not None]
    if not candidates:
        return 0
    docs = {m["_db_id"]: meeting_document(m) for m in candidates}
    hashes = {mid: content_hash(text) for mid, text in docs.items()}
    with store.connect() as conn:
        existing = {
            r["meeting_id"]: r["content_hash"]
            for r in conn.execute(
                "SELECT meeting_id, content_hash FROM meeting_embeddings WHERE model = %s AND meeting_id = ANY(%s::bigint[])",
                (embedder.name, list(docs.keys())),
            )
        }
    todo = [mid for mid, h in hashes.items() if existing.get(mid) != h][:max_batch]
    if not todo:
        return 0
    vectors = embedder.embed_documents([docs[mid] for mid in todo])
    with store.connect() as conn:
        for mid, vec in zip(todo, vectors):
            conn.execute(
                """INSERT INTO meeting_embeddings (meeting_id, model, content_hash, embedding)
                   VALUES (%s, %s, %s, %s::vector)
                   ON CONFLICT (meeting_id, model)
                   DO UPDATE SET content_hash = EXCLUDED.content_hash, embedding = EXCLUDED.embedding, embedded_at = now()""",
                (mid, embedder.name, hashes[mid], _vector(vec)),
            )
    return len(todo)


def try_embed_meeting(store: MeetingStore, meeting_db_id: int, *, embedder: MemoryEmbedder | None = None) -> bool:
    """Best-effort embedding right after finalizing or correcting minutes; never raises."""
    emb = embedder if embedder is not None else meeting_embedder()
    if emb is None:
        return False
    try:
        doc_row = _load_meeting_for_embedding(store, meeting_db_id)
        if doc_row is None:
            return False
        text = meeting_document(doc_row)
        digest = content_hash(text)
        vec = emb.embed_documents([text])[0]
        with store.connect() as conn:
            conn.execute(
                """INSERT INTO meeting_embeddings (meeting_id, model, content_hash, embedding)
                   VALUES (%s, %s, %s, %s::vector)
                   ON CONFLICT (meeting_id, model)
                   DO UPDATE SET content_hash = EXCLUDED.content_hash, embedding = EXCLUDED.embedding, embedded_at = now()""",
                (meeting_db_id, emb.name, digest, _vector(vec)),
            )
        return True
    except (EmbedUnavailable, Exception) as e:
        log.warning("meeting embedding skipped (meeting_id=%s): %s", meeting_db_id, e)
        return False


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
        raise SystemExit("no embedding model is configured (MEETING_EMBED_PROVIDER / MEMORY_EMBED_API_KEY)")
    store = MeetingStore(args.schema)
    with store.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT m.id FROM meetings m JOIN minutes mi ON mi.meeting_id = m.id WHERE mi.status = 'final' ORDER BY m.id")]
    done = sum(1 for mid in ids if try_embed_meeting(store, mid, embedder=emb))
    print(json.dumps({"model": emb.name, "embedded": done, "total": len(ids)}))


if __name__ == "__main__":
    main()
