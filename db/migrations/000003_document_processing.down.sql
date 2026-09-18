DROP TABLE IF EXISTS document_pages;
ALTER TABLE documents
    DROP COLUMN IF EXISTS processed_at,
    DROP COLUMN IF EXISTS metadata,
    DROP COLUMN IF EXISTS page_count,
    DROP COLUMN IF EXISTS parser_version;
