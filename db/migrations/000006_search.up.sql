CREATE INDEX document_embeddings_embedding_hnsw_idx
    ON document_embeddings USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
