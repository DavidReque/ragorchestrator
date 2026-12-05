ALTER TABLE document_chunks
    ADD COLUMN search_vector tsvector
    GENERATED ALWAYS AS (to_tsvector('simple', text_content)) STORED;

CREATE INDEX document_chunks_search_vector_gin_idx
    ON document_chunks USING gin (search_vector);
