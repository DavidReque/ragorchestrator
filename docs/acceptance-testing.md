# Acceptance Testing

This flow verifies upload, parser processing, chunk creation, embedding completion, semantic search, grounded answers, outbox delivery, and post-completion idempotency. It is an expected procedure, not a report that has already been run.

## Prerequisites

Install Docker Compose, Go, Python, and `pytest`. Place a text-bearing `sample.pdf` in the repository root. Configure `TEST_DATABASE_URL` or `DATABASE_URL` for host-side Go integration tests, for example:

```text
postgres://rag:rag@localhost:5432/rag?sslmode=disable
```

The Compose environment is not inherited by host commands.

## POSIX Shell

1. Start the stack and wait until the API health check is healthy:

   ```text
   make acceptance-up
   curl http://localhost:8080/healthz
   ```

2. Create the local tenant and issue an API key using the configured `ADMIN_API_KEY` (`dev-admin-key` by default in Compose):

   ```text
   tenant_json=$(curl -s -X POST http://localhost:8080/admin/tenants \
     -H "Authorization: Bearer dev-admin-key" \
     -H "Content-Type: application/json" \
     -d '{"name":"Local tenant","slug":"local"}')
   tenant_id=$(echo "$tenant_json" | python -c "import sys, json; print(json.load(sys.stdin)['id'])")
   key_json=$(curl -s -X POST "http://localhost:8080/admin/tenants/$tenant_id/keys" \
     -H "Authorization: Bearer dev-admin-key" \
     -H "Content-Type: application/json" \
     -d '{"name":"acceptance"}')
   tenant_api_key=$(echo "$key_json" | python -c "import sys, json; print(json.load(sys.stdin)['api_key'])")
   ```

3. Stop the chunker before uploading so parser completion can be observed:

   ```text
   docker compose -f deployments/docker/docker-compose.yml stop chunker
   ```

4. Upload the PDF:

   ```text
   curl -i -X POST http://localhost:8080/upload -H "Authorization: Bearer $tenant_api_key" -F "file=@sample.pdf;type=application/pdf"
   ```

   The response must be `201` with document and process-task IDs and an initial `queued` status.

5. Poll until the document and parser task are completed and the chunk task is queued:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, status, page_count, parser_version FROM documents ORDER BY created_at DESC LIMIT 1;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, page_number, left(text_content, 120), metadata FROM document_pages ORDER BY page_number;"
   ```

   The expected transient state is `documents.status = completed`, the parser task is `completed`, the `document.chunk` task is `queued`, and no chunk rows exist yet. The chunk outbox event may be `pending`, `processing`, or `published` while the worker is stopped.

6. Start the chunker and wait for completion:

   ```text
   docker compose -f deployments/docker/docker-compose.yml start chunker
   ```

   Poll tasks and chunks:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, page_start, page_end, char_start, char_end, content_hash, LEFT(text_content, 120) FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT COUNT(*) AS chunk_count, COUNT(DISTINCT chunk_index) AS unique_chunk_indexes, COUNT(*) > 0 AS has_chunks, COUNT(*) = COUNT(DISTINCT chunk_index) AS indexes_are_unique FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1);"
   ```

   The final state must have a completed document, completed parser and chunk tasks, one `document.chunk` task, chunks present, and unique chunk indexes.

7. Verify embedding completion. The embedder processes chunks automatically. Poll the tasks and inspect embeddings:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
   ```

   Expected: one `document.process` task `completed`, one `document.chunk` task `completed`, and one `document.embed` task `completed`.

   Verify chunk and embedding alignment:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT e.document_id, e.chunk_index, vector_dims(e.embedding) AS dimensions, e.content_hash, e.model_name, e.embedder_version, LEFT(c.text_content, 120) AS chunk_preview FROM document_embeddings AS e JOIN document_chunks AS c ON c.document_id = e.document_id AND c.chunk_index = e.chunk_index WHERE e.document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY e.chunk_index;"
   ```

   Assert equal counts and dimension 384:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT (SELECT COUNT(*) FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1)) AS chunk_count, (SELECT COUNT(*) FROM document_embeddings WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1)) AS embedding_count, (SELECT COUNT(*) FROM document_embeddings WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) AND vector_dims(embedding) = 384) AS dim_384_count;"
   ```

   Expected: equal chunk and embedding counts, `dim_384_count` equals both counts.

8. Verify semantic search after the embedding task is completed:

   ```text
   curl -i -X POST http://localhost:8080/search \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5}'
   ```

   Expected: `200` with a `results` array. Each item contains `document_id`, `filename`, `chunk_index`, `content`, and `score` (`1 - cosine distance`, higher is closer). The best match should contain text from the uploaded PDF. `limit` defaults to `10`; values outside `1..50` return `400`.

   Before embeddings complete, a valid request returns `200` with `{"results":[]}`. An invalid `X-Tenant-ID` or body returns `400` with `{"error":"bad_request"}`. HNSW ranking is approximate, so do not assert an exact global ordering for a large corpus.

9. Verify grounded answers after configuring a compatible local or external provider:

   ```text
   curl -i -X POST http://localhost:8080/answer \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5}'
   ```

   Expected: `200` with a non-null `answer` containing `[n]` markers and a `citations` array whose `id`, `document_id`, `filename`, `chunk_index`, and `content` match chunks of this tenant. `limit` defaults to `5`; values outside `1..10` return `400`. If no provider is configured, expect `503` with `{"error":"service_unavailable"}`; if the tenant has no completed embeddings, expect `200` with `{"answer":null,"citations":[]}`. Configure a compatible endpoint through the variables in [Configuration](configuration.md) before expecting a generated answer, and never commit a real key.

10. (Optional) Verify key revocation: capture the key ID from the key creation response and revoke it; subsequent `/upload`, `/search`, or `/answer` calls must return `401 {"error":"unauthorized"}`:

   ```text
   key_id=$(echo "$key_json" | python -c "import sys, json; print(json.load(sys.stdin)['id'])")
   curl -i -X DELETE "http://localhost:8080/admin/tenants/$tenant_id/keys/$key_id" \
     -H "Authorization: Bearer dev-admin-key"
   curl -i -X POST http://localhost:8080/search \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5}'
   ```

11. Inspect logs and run the post-completion idempotency smoke check:

   ```text
   docker compose -f deployments/docker/docker-compose.yml logs api parser chunker embedder search
   docker compose -f deployments/docker/docker-compose.yml restart chunker
   docker compose -f deployments/docker/docker-compose.yml restart embedder
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, content_hash FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, vector_dims(embedding) AS dimensions, content_hash FROM document_embeddings WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
   ```

   The terminal chunk task, chunk rows, embed task, and embedding rows must remain unchanged after restart.

12. Run the tests:

   ```text
   go test ./...
   python -m pytest workers/parser/tests -q
   python -m pytest workers/chunker/tests -q
   python -m pytest workers/embedder/tests -q
   python -m pytest services/search/tests -q
   ```

## PowerShell

Use the same flow with these PowerShell-specific commands:

```powershell
make acceptance-up
$adminKey = "dev-admin-key"
$tenantJson = (curl.exe -s -X POST http://localhost:8080/admin/tenants `
  -H "Authorization: Bearer $adminKey" `
  -H "Content-Type: application/json" `
  -d '{"name":"Local tenant","slug":"local"}' | ConvertFrom-Json)
$tenantId = $tenantJson.id
$keyJson = (curl.exe -s -X POST "http://localhost:8080/admin/tenants/$tenantId/keys" `
  -H "Authorization: Bearer $adminKey" `
  -H "Content-Type: application/json" `
  -d '{"name":"acceptance"}' | ConvertFrom-Json)
$tenantApiKey = $keyJson.api_key
docker compose -f deployments/docker/docker-compose.yml stop chunker
curl.exe -i -X POST http://localhost:8080/upload -H "Authorization: Bearer $tenantApiKey" -F "file=@sample.pdf;type=application/pdf"
docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
docker compose -f deployments/docker/docker-compose.yml start chunker
docker compose -f deployments/docker/docker-compose.yml logs api parser chunker embedder search
docker compose -f deployments/docker/docker-compose.yml restart embedder
$searchBody = '{"query":"known phrase from the PDF","limit":5}'
curl.exe -i -X POST http://localhost:8080/search -H "Authorization: Bearer $tenantApiKey" -H "Content-Type: application/json" -d $searchBody
$answerBody = '{"query":"known phrase from the PDF","limit":5}'
curl.exe -i -X POST http://localhost:8080/answer -H "Authorization: Bearer $tenantApiKey" -H "Content-Type: application/json" -d $answerBody
# Optional: revoke the key and verify 401
# curl.exe -i -X DELETE "http://localhost:8080/admin/tenants/$tenantId/keys/$($keyJson.id)" -H "Authorization: Bearer $adminKey"
go test ./...
python -m pytest workers/parser/tests -q
python -m pytest workers/chunker/tests -q
python -m pytest workers/embedder/tests -q
python -m pytest services/search/tests -q
```

Run the PostgreSQL queries from the POSIX flow with the same `docker compose ... exec postgres psql ...` commands. Poll until the transient and final states described above are reached.

## Cleanup

```text
make acceptance-down
```

To remove all local Compose volumes, including the development database, RabbitMQ state, and uploaded files:

```text
docker compose -f deployments/docker/docker-compose.yml down -v
```
