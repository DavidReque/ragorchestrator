ALTER TABLE documents
    ADD COLUMN metadata JSONB NOT NULL DEFAULT '{}'::jsonb;

CREATE INDEX documents_metadata_gin_idx
    ON documents USING GIN (metadata jsonb_path_ops);
