DROP INDEX IF EXISTS document_chunks_search_vector_gin_idx;

ALTER TABLE document_chunks
    DROP COLUMN IF EXISTS search_vector;
