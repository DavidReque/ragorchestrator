CREATE UNIQUE INDEX documents_tenant_checksum_unique_idx
    ON documents (tenant_id, checksum_sha256)
    WHERE checksum_sha256 IS NOT NULL;
