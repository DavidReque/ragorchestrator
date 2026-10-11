CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE outbox_events
    DROP CONSTRAINT outbox_events_event_type_check;

ALTER TABLE outbox_events
    ADD CONSTRAINT outbox_events_event_type_check
    CHECK (event_type IN ('document.process', 'document.chunk', 'document.embed'));

CREATE TABLE document_embeddings (
    document_id UUID NOT NULL,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    embedding vector(384) NOT NULL,
    content_hash CHAR(64) NOT NULL,
    model_name TEXT NOT NULL,
    embedder_version TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (document_id, chunk_index),
    FOREIGN KEY (document_id, chunk_index)
        REFERENCES document_chunks (document_id, chunk_index)
        ON DELETE CASCADE
);

CREATE INDEX document_embeddings_document_id_idx
    ON document_embeddings (document_id);
