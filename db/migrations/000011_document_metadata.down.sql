DROP INDEX IF EXISTS documents_metadata_gin_idx;

ALTER TABLE documents
    DROP COLUMN IF EXISTS metadata;
