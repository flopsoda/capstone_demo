-- Semantic search vectors for finalized meeting minutes (one vector per meeting and embedding model).
-- Models are keyed by "<provider>:<model>" so vectors of different models are never compared.

CREATE TABLE meeting_embeddings (
    meeting_id    bigint NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    model         text NOT NULL,
    content_hash  text NOT NULL,
    embedding     public.vector NOT NULL,
    embedded_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (meeting_id, model)
);
