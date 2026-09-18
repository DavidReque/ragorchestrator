ALTER TABLE documents
    ADD COLUMN parser_version TEXT,
    ADD COLUMN page_count INTEGER CHECK (page_count IS NULL OR page_count >= 0),
    ADD COLUMN metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN processed_at TIMESTAMPTZ;

CREATE TABLE document_pages (
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL CHECK (page_number > 0),
    text_content TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (document_id, page_number)
);

CREATE INDEX document_pages_document_id_idx ON document_pages (document_id);
