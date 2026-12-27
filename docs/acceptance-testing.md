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

4. Upload the PDF and capture the document ID:

   ```text
   upload_response=$(curl -s -X POST http://localhost:8080/upload -H "Authorization: Bearer $tenant_api_key" -F "file=@sample.pdf;type=application/pdf")
   document_id=$(echo "$upload_response" | python -c "import sys, json; print(json.load(sys.stdin)['document_id'])")
   echo "$upload_response"
   ```

   The response must be `201` with document and process-task IDs and an initial `queued` status.

5. Poll until the document and parser task are completed and the chunk task is queued. While the chunker is stopped, query the document status:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, status, page_count, parser_version FROM documents ORDER BY created_at DESC LIMIT 1;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, page_number, left(text_content, 120), metadata FROM document_pages ORDER BY page_number;"
   ```

   The expected transient state is `documents.status = completed` (with `parser_version = parser-v2`—or `parser-v2-ocr` when running the optional `parser-ocr` profile—and verified canonical `content_type`), the parser task is `completed`, the `document.chunk` task is `queued` (with `"chunker_version": "structure-v1"` in `payload`), and no chunk rows exist yet. Each `document_pages.metadata` row includes `dialect`, `unit_type`, `char_count`, `has_tables`, `low_text_signal` (plus `multi_column`, `ocr_applied`, and `ocr_engine` when OCR is applied on PDFs, or `unit_label` for sheets/slides). The chunk outbox event may be `pending`, `processing`, or `published` while the worker is stopped.

   For `POST /upload`, supported formats are `PDF`, `DOCX`, `XLSX`, `PPTX`, `HTML`, `MD`, and `TXT`, detected by content regardless of client headers; unsupported formats must return `415 {"error":"unsupported_media_type"}`, and empty, corrupt, truncated, zip-bomb, or non-UTF-8 files must return `400 {"error":"invalid_file"}`.

   Verify the same state through the API. `GET /documents/$document_id` should show `status = completed`, `pipeline_status = processing`, `stages.parse.status = completed`, `stages.chunk.status = queued`, and `stages.embed.status = pending`:

   ```text
   curl -s http://localhost:8080/documents/$document_id -H "Authorization: Bearer $tenant_api_key"
   ```

   Attempting to delete a processing document must return `409`:

   ```text
   curl -i -X DELETE http://localhost:8080/documents/$document_id -H "Authorization: Bearer $tenant_api_key"
   ```

   Expected: `409 Conflict` with body `{"error":"document_processing"}`.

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

   Verify the final state through the API. `GET /documents/$document_id` should show `pipeline_status = ready` with matching `chunk_count` and `embedding_count`:

   ```text
   curl -s http://localhost:8080/documents/$document_id -H "Authorization: Bearer $tenant_api_key"
   ```

   List tenant documents:

   ```text
   curl -s "http://localhost:8080/documents?limit=10" -H "Authorization: Bearer $tenant_api_key"
   ```

   Verify chunk and embedding alignment:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT e.document_id, e.chunk_index, vector_dims(e.embedding) AS dimensions, e.content_hash, e.model_name, e.embedder_version, LEFT(c.text_content, 120) AS chunk_preview FROM document_embeddings AS e JOIN document_chunks AS c ON c.document_id = e.document_id AND c.chunk_index = e.chunk_index WHERE e.document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY e.chunk_index;"
   ```

   Assert equal counts and dimension 384:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT (SELECT COUNT(*) FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1)) AS chunk_count, (SELECT COUNT(*) FROM document_embeddings WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1)) AS embedding_count, (SELECT COUNT(*) FROM document_embeddings WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) AND vector_dims(embedding) = 384) AS dim_384_count;"
   ```

   Expected: equal chunk and embedding counts, `dim_384_count` equals both counts.

8. Verify retry behavior:

    A ready document cannot be retried:

    ```text
    curl -i -X POST http://localhost:8080/documents/$document_id/retry \
      -H "Authorization: Bearer $tenant_api_key"
    ```

    Expected: `409 Conflict` with body `{"error":"document_already_ready"}`.

    If a document is failed, `POST /documents/$document_id/retry` re-queues the failed stage. Query the document after retrying to confirm `pipeline_status` returns to `processing` and the failed stage shows `status = queued` with `attempts = 0`.

9. Verify semantic and hybrid search after the embedding task is completed:

   ```text
   curl -i -X POST http://localhost:8080/search \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5}'

   curl -i -X POST http://localhost:8080/search \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d "{\"query\":\"frase conocida del PDF\",\"limit\":5,\"document_ids\":[\"$document_id\"],\"min_score\":0.1}"

   curl -i -X POST http://localhost:8080/search \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5,"mode":"hybrid"}'

   # When RERANK_MODEL is configured (e.g., RERANK_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2):
   curl -i -X POST http://localhost:8080/search \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5,"mode":"hybrid","rerank":true}'
   ```

   Expected: `200` with a `results` array. Each item contains `document_id`, `filename`, `chunk_index`, `page_start`, `page_end`, `content`, and `score` (`1 - cosine distance` in `"semantic"` mode, normalized RRF in `[0, 1]` in `"hybrid"` mode, or sigmoid-normalized cross-encoder score in `(0, 1)` when `rerank: true`; higher is closer). The best match should contain text from the uploaded PDF. `limit` defaults to `10`; values outside `1..50` return `400`. The optional `mode` field accepts `"semantic"` (default when omitted or `null`) or `"hybrid"`; any other value returns `400 {"error":"bad_request"}`. The optional `rerank` boolean defaults to `false` (returns `503 {"error":"service_unavailable"}` when `true` without `RERANK_MODEL` configured). The optional `document_ids` array (`1..50` UUIDs) restricts retrieval to those tenant documents, and the optional `min_score` float (`0.0..1.0`, inclusive) filters out chunks scoring below the threshold.

   Before embeddings complete, a valid request returns `200` with `{"results":[]}`. An invalid `X-Tenant-ID` or body returns `400` with `{"error":"bad_request"}`. HNSW ranking is approximate, so do not assert an exact global ordering for a large corpus.

10. Verify grounded answers after configuring a compatible local or external provider:

   ```text
   curl -i -X POST http://localhost:8080/answer \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5}'

   curl -i -X POST http://localhost:8080/answer \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d "{\"query\":\"frase conocida del PDF\",\"limit\":5,\"document_ids\":[\"$document_id\"],\"min_score\":0.1,\"mode\":\"hybrid\"}"

   curl -N -i -X POST http://localhost:8080/answer \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5,"stream":true}'
   ```

   Expected: `200` with a non-null `answer` containing `[n]` markers and a `citations` array whose `id`, `document_id`, `filename`, `chunk_index`, `page_start`, `page_end`, and `content` match chunks of this tenant (filtered by `mode`, `document_ids`, and `min_score` when provided). With `"stream": true`, expect `200` with `Content-Type: text/event-stream; charset=utf-8`, incremental `event: delta` chunks (`{"delta":"..."}`), and a final `event: done` payload (`{"answer":...,"citations":[...]}` or `{"answer":null,"citations":[]}` when no chunks match or citations fail validation); mid-stream failures emit `event: error` (`{"error":"service_unavailable"}`). `limit` defaults to `5`; values outside `1..10` return `400`. If no provider is configured, expect `503` with `{"error":"service_unavailable"}`; if the tenant has no completed embeddings matching the filters, expect `200` with `{"answer":null,"citations":[]}` (or the single `done` SSE event when streaming). Configure a compatible endpoint through the variables in [Configuration](configuration.md) before expecting a generated answer, and never commit a real key.

11. (Optional) Delete the terminal document and verify it is gone:

    ```text
    curl -i -X DELETE http://localhost:8080/documents/$document_id -H "Authorization: Bearer $tenant_api_key"
    curl -s http://localhost:8080/documents/$document_id -H "Authorization: Bearer $tenant_api_key"
    ```

    Expected: `DELETE` returns `204 No Content`; the following `GET` returns `404 Not Found` with body `{"error":"document_not_found"}`.

12. (Optional) Verify key revocation: capture the key ID from the key creation response and revoke it; subsequent `/upload`, `/search`, or `/answer` calls must return `401 {"error":"unauthorized"}`:

   ```text
   key_id=$(echo "$key_json" | python -c "import sys, json; print(json.load(sys.stdin)['id'])")
   curl -i -X DELETE "http://localhost:8080/admin/tenants/$tenant_id/keys/$key_id" \
     -H "Authorization: Bearer dev-admin-key"
   curl -i -X POST http://localhost:8080/search \
     -H "Authorization: Bearer $tenant_api_key" \
     -H "Content-Type: application/json" \
     -d '{"query":"frase conocida del PDF","limit":5}'
   ```

13. Inspect logs and run the post-completion idempotency smoke check:

   ```text
   docker compose -f deployments/docker/docker-compose.yml logs api parser chunker embedder search
   docker compose -f deployments/docker/docker-compose.yml restart chunker
   docker compose -f deployments/docker/docker-compose.yml restart embedder
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, content_hash FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, vector_dims(embedding) AS dimensions, content_hash FROM document_embeddings WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
   ```

   The terminal chunk task, chunk rows, embed task, and embedding rows must remain unchanged after restart.

14. Run the tests:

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
$uploadResponse = (curl.exe -s -X POST http://localhost:8080/upload -H "Authorization: Bearer $tenantApiKey" -F "file=@sample.pdf;type=application/pdf" | ConvertFrom-Json)
$documentId = $uploadResponse.document_id
$documentId
docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
# While chunker is stopped, pipeline_status is processing and DELETE is rejected
curl.exe -s http://localhost:8080/documents/$documentId -H "Authorization: Bearer $tenantApiKey"
curl.exe -i -X DELETE http://localhost:8080/documents/$documentId -H "Authorization: Bearer $tenantApiKey"
docker compose -f deployments/docker/docker-compose.yml start chunker
docker compose -f deployments/docker/docker-compose.yml logs api parser chunker embedder search
docker compose -f deployments/docker/docker-compose.yml restart embedder
# After chunker and embedder finish, pipeline_status is ready
curl.exe -s http://localhost:8080/documents/$documentId -H "Authorization: Bearer $tenantApiKey"
curl.exe -s "http://localhost:8080/documents?limit=10" -H "Authorization: Bearer $tenantApiKey"
$searchBody = '{"query":"known phrase from the PDF","limit":5}'
curl.exe -i -X POST http://localhost:8080/search -H "Authorization: Bearer $tenantApiKey" -H "Content-Type: application/json" -d $searchBody
$hybridSearchBody = '{"query":"known phrase from the PDF","limit":5,"mode":"hybrid"}'
curl.exe -i -X POST http://localhost:8080/search -H "Authorization: Bearer $tenantApiKey" -H "Content-Type: application/json" -d $hybridSearchBody
# Optional when RERANK_MODEL is configured:
# $rerankSearchBody = '{"query":"known phrase from the PDF","limit":5,"mode":"hybrid","rerank":true}'
# curl.exe -i -X POST http://localhost:8080/search -H "Authorization: Bearer $tenantApiKey" -H "Content-Type: application/json" -d $rerankSearchBody
$answerBody = '{"query":"known phrase from the PDF","limit":5}'
curl.exe -i -X POST http://localhost:8080/answer -H "Authorization: Bearer $tenantApiKey" -H "Content-Type: application/json" -d $answerBody
$answerStreamBody = '{"query":"known phrase from the PDF","limit":5,"stream":true}'
curl.exe -N -i -X POST http://localhost:8080/answer -H "Authorization: Bearer $tenantApiKey" -H "Content-Type: application/json" -d $answerStreamBody
# Optional: delete the document and verify 404, then revoke the key and verify 401
# curl.exe -i -X DELETE "http://localhost:8080/documents/$documentId" -H "Authorization: Bearer $tenantApiKey"
# curl.exe -s "http://localhost:8080/documents/$documentId" -H "Authorization: Bearer $tenantApiKey"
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
