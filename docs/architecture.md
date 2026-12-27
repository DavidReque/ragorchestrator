# Architecture

RAG Orchestrator accepts supported documents (`PDF`, `DOCX`, `XLSX`, `PPTX`, `HTML`, `MD`, and `TXT`) synchronously, persists their verified metadata and processing task in PostgreSQL, and uses an outbox dispatcher to publish asynchronous work through RabbitMQ.

## Repository Layout

| Path | Responsibility |
| --- | --- |
| `cmd/api/` | Loads configuration, wires dependencies, starts the HTTP server, and handles shutdown. |
| `internal/config/` | Environment configuration, defaults, and validation. |
| `internal/auth/` | Tenant API key validation and authentication middleware. |
| `internal/ratelimit/` | Per-tenant fixed-window rate limiting middleware for `upload`, `search`, and `answer`. |
| `internal/admin/` | Operator-protected tenant and API key management endpoints. |
| `internal/upload/` | Upload validation, persistence orchestration, and `POST /upload`. |
| `internal/status/` | Liveness and readiness endpoints. |
| `internal/search/` | Public `POST /search` handler, internal search client, and readiness probe. |
| `internal/answer/` | Public `POST /answer` handler and internal answer client. |
| `internal/processing/` | Event contracts, RabbitMQ publisher, and outbox dispatcher. |
| `internal/http/` | HTTP router composition. |
| `internal/httpjson/` | Shared strict JSON decoding and JSON response/error helpers. |
| `internal/query/` | Shared query validation (`document_ids`, `min_score`, `mode`, `rerank`), HTTP URL parsing, and internal search/answer HTTP client helper. |
| `internal/metadata/` | Strict flat scalar `metadata` and `metadata_filter` validation and JSON parsing shared across upload, documents, search, and answer. |
| `internal/observability/` | `X-Request-ID` correlation, tenant ID log recorder, JSON request logging middleware, and Prometheus 0.0.4 metrics registry. |
| `internal/storage/` | Local multiformat document storage, content-based MIME detection (PDF signature, OOXML manifest with zip-bomb caps, UTF-8 text validation), and 25 MB default size validation. |
| `internal/store/` | PostgreSQL models and transactional repository operations. |
| `internal/documents/` | Public document status, listing (`?metadata=...`), metadata update (`PATCH /documents/{id}`), retry, and terminal deletion HTTP handlers. |
| `db/migrations/` | Versioned schema for tenants, documents, tasks, pages, chunks, and outbox events. |
| `workers/shared/` | Shared Python library (`rag_worker_shared`) for worker events, config parsing, logging/ACK helpers, RabbitMQ runner, and base task repository operations (maintaining a single persistent transactional connection per worker with idle health checks and automatic reconnection). |
| `workers/parser/` | Routes supported formats via `ParserRouter` (`parser-v2`), extracts structured PDF tables/headings/multi-column order (plus opt-in isolated Tesseract OCR via `Dockerfile.ocr`, `OCR_ENABLED=false` by default), persists normalized Markdown units in `document_pages` with per-unit `metadata` (`dialect`, `unit_type`, `unit_label`, `char_count`, `has_tables`, `low_text_signal`, `multi_column`, `ocr_applied`, optional `ocr_engine`), and creates chunking work. |
| `workers/chunker/` | Reads persisted pages and `document_pages.metadata`, builds `structure-v1` Markdown/table-aware chunks (preserving `chars-v1` for A/B evaluation), and writes `document_chunks`. |
| `workers/embedder/` | Reads chunks from PostgreSQL and writes `document_embeddings`. |
| `services/search/` | Private HTTP service that embeds queries, retrieves similar chunks via a bounded `psycopg_pool.ConnectionPool` (registering `pgvector` once per physical connection and releasing connections before CPU/LLM work), and generates grounded answers. |
| `deployments/docker/` | Local Compose stack and API image. |
| `deployments/k8s/` | Kubernetes resources for the API and workers. |

## Local Services

| Service | Role | Local contract |
| --- | --- | --- |
| `postgres` | Stores tenants, documents, pages, tasks, chunks, and outbox events. | Port `5432` |
| `rabbitmq` | Carries document-processing events. | AMQP `5672`; management UI `15672` |
| `migrate` | Applies migrations before application services start. | Uses local PostgreSQL |
| `api` | Exposes upload, search, answer and admin endpoints and runs the outbox dispatcher. | HTTP `8080` |
| `parser` | Extracts normalized Markdown units and creates chunking work. | Shares `rag-uploads` with the API |
| `parser-ocr` | Optional `ocr` profile replacing `parser` with offline Tesseract OCR for scanned PDFs. | Shares `rag-uploads` with the API (opt-in) |
| `chunker` | Reads pages from PostgreSQL and persists chunks. | Does not mount `rag-uploads` |
| `embedder` | Reads chunks from PostgreSQL and persists embeddings. | Does not mount `rag-uploads` |
| `search` | Embeds queries, ranks chunks, and generates answers with the configured LLM. | Internal only; no host port |

## Processing Flow

```mermaid
flowchart TB
    Client["Client: POST /upload, /search, or /answer"] --> API["Go API"]
    API --> Storage[("Shared uploads volume")]
    API --> DB[("PostgreSQL")]
    API --> Search["Search service"]
    Search --> DB
    Search --> LLM["Configured LLM<br/>local or external"]
    DB --> Dispatcher["Outbox dispatcher"]
    Dispatcher --> RabbitMQ["RabbitMQ"]
    RabbitMQ --> Parser["Parser worker"]
    Storage -.-> Parser
    Parser --> DB
    DB --> Dispatcher
    RabbitMQ --> Chunker["Chunker worker"]
    Chunker --> DB
    RabbitMQ --> Embedder["Embedder worker"]
    Embedder --> DB
```

The upload responds with `201` only after one PostgreSQL transaction has stored the document (including verified canonical `content_type` and optional flat `metadata`), process task, and `document.process` outbox row. Invalid `metadata` in `POST /upload` is rejected with `400 {"error":"bad_request"}` before storing the file; unsupported formats return `415 {"error":"unsupported_media_type"}`, empty/corrupt/zip-bomb/non-UTF-8 files return `400 {"error":"invalid_file"}`, and oversized files return `413 {"error":"size_exceeded"}`. RabbitMQ is not contacted during the upload. A partial unique index on `documents (tenant_id, checksum_sha256) WHERE checksum_sha256 IS NOT NULL` prevents duplicate documents within the same tenant; when violated, the API removes the newly written file and returns `409 {"error":"duplicate_document","document_id":"<uuid>"}`. Deleting a terminal document (`ready` or `failed`) via `DELETE /documents/{document_id}` allows the tenant to upload that document again.

## Authentication Flow

All public endpoints (`POST /upload`, `POST /search`, `POST /answer`) require a tenant API key in the `Authorization: Bearer <api_key>` header. The key is resolved against the `tenant_api_keys` table using the `SHA-256` hash of the provided token; the stored row is joined with `tenants` to verify that the tenant is active. If the client also sends `X-Tenant-ID`, it must match the tenant ID associated with the authenticated key.

Tenant and key management happens through `/admin/*`, which is protected by a single deployment-wide `ADMIN_API_KEY` compared in constant time. When `ADMIN_API_KEY` is not configured, `/admin/*` returns `503 service_unavailable`; invalid or missing bearer tokens return `401 unauthorized`.

The service does not store API keys in plain text. PostgreSQL holds only a short `key_prefix` (for identification) and the `key_hash`. The plaintext key is returned once, in the `201` response of `POST /admin/tenants/{tenant_id}/keys`.

For `POST /upload`, `POST /search`, and `POST /answer`, requests pass through `auth.RequireTenant` → `ratelimit.Middleware` → feature handler. The rate limiter increments a per-tenant, per-bucket counter in the `tenant_rate_limits` table (one row per `(tenant_id, bucket)` with a fixed one-minute UTC window) before the feature handler reads or processes the request. When the count exceeds the configured per-minute limit, the middleware responds with `429 {"error":"rate_limited"}` and a `Retry-After` header in whole seconds; a database error while counting returns `503 {"error":"service_unavailable"}`. `GET/DELETE/POST /documents*`, `/admin/*`, `/healthz`, and `/readyz` are not rate limited.

The dispatcher leases pending outbox rows, publishes them with publisher confirms, and marks them `published` only after confirmation. Failed publishes return to `pending` with exponential backoff. Delivery is at least once, so workers must handle duplicate events idempotently.

The parser reads `documents.content_type` during task claiming and routes the uploaded file from the shared volume through `ParserRouter` (`parser-v2`) to format-specific parsers (hardened with `defusedxml` and row/column/char limits for OOXML, and two-pass PyMuPDF table/heading/multi-column extraction for PDF). When running the optional OCR deployment (`OCR_ENABLED=true`, `Dockerfile.ocr`), `PdfParser` selectively runs offline Tesseract OCR on `low_text_signal` pages under per-page, document-deadline, page-count, and pixel-cap guards while `rag_worker_shared.runner` pumps AMQP heartbeats on the main thread. It persists normalized Markdown units in `document_pages` with technical per-unit metadata (`dialect`, `unit_type`, optional `unit_label`, `char_count`, `has_tables`, `low_text_signal`, and on PDFs `multi_column`, `ocr_applied`, and `ocr_engine` when applied) without modifying `documents.metadata`, and in the same transaction marks the process task and document complete while creating one `document.chunk` task and outbox event. The chunker reads those pages and their metadata from PostgreSQL, applies `structure-v1` (preserving Markdown headings, atomic/row-split GFM tables with repeated headers, and isolated `sheet`/`slide` units; `chars-v1` remains selectable for A/B testing), and persists `document_chunks` before acknowledging the event. Chunker completion also creates one `document.embed` task and outbox event atomically. The embedder reads chunks from PostgreSQL, generates vectors with a local `sentence-transformers/all-MiniLM-L6-v2` model, persists `document_embeddings`, and acknowledges the event. Across all three workers, `rag_worker_shared` maintains a single persistent transactional connection per worker with idle health checks and automatic reconnection.

## Search Flow

The public `POST /search` handler validates `X-Tenant-ID` and the JSON body, then calls the private Python search service with the tenant, query, limit, optional `document_ids` list (`1..50` UUIDs, validated and deduplicated in Go), optional `metadata_filter` object (`1..20` flat scalar keys, validated in Go and Python), optional `min_score` (`0.0..1.0`, validated in Go), optional `mode` (`"semantic"` when omitted or `null`, or `"hybrid"`; any other value or non-string type returns `400 {"error":"bad_request"}`), and optional `rerank` boolean (`false` when omitted or `null`; non-booleans return `400 {"error":"bad_request"}`). The service embeds the query with the same model and version used for document embeddings, then queries PostgreSQL through a bounded `psycopg_pool.ConnectionPool` (registering `pgvector` once per physical connection and releasing connections before CPU/LLM work):

- **Semantic mode (`"semantic"`, default):** queries `document_embeddings` joined with `document_chunks` by cosine distance (`<=>`), applying active tenant, `completed` document, completed `document.embed` task, matching embedding model/version, optional `d.id = ANY(%(document_ids)s)`, and optional `d.metadata @> %(metadata_filter)s::jsonb` filters (indexed by GIN `documents_metadata_gin_idx`). Results include `page_start` and `page_end` from `document_chunks`, are ordered by distance (`score = 1 - cosine distance`), limited to the requested top-k, and—when `min_score` is provided—filtered to chunks with `score >= min_score`. The HNSW index uses `vector_cosine_ops` and makes ranking approximate; a filtered top-k may return fewer rows than the requested limit.
- **Hybrid mode (`"hybrid"`):** uses a single checked-out connection per request to fetch up to `min(max(limit * 4, 20), 100)` candidates from both the cosine vector branch and a lexical full-text branch over `document_chunks.search_vector` (`tsvector GENERATED ALWAYS AS (to_tsvector('simple', text_content)) STORED`, indexed with GIN `document_chunks_search_vector_gin_idx`). The lexical branch uses `websearch_to_tsquery('simple', %(query_text)s)` and `ts_rank_cd` with the exact same tenant, readiness, model/version, optional `document_ids`, and optional `metadata_filter` filters (queries with no lexemes, such as punctuation-only strings, produce an empty lexical branch and degrade cleanly to vector-only candidates). Both ranked lists are combined via normalized Reciprocal Rank Fusion (`k = 60`, divided by `2 / (k + 1)` so `score` stays in `[0, 1]`), sorted deterministically by `(-score, best_rank, str(document_id), chunk_index)`, sliced to `limit`, and then filtered by `min_score` if provided.
- **Optional cross-encoder reranking (`rerank: true`):** requires `RERANK_MODEL` to be configured on `services/search` (otherwise returns `503 service_unavailable`). When enabled, first-stage retrieval (in either `"semantic"` or `"hybrid"` mode) fetches `max(limit, min(max(limit * 4, 20), RERANK_MAX_CANDIDATES))` candidates without applying `min_score` beforehand. If candidates are found, the local `CrossEncoder` scores each `(query, content)` pair, normalizes logits to `(0, 1)` via a numerically stable sigmoid, sorts by `(-score, original_index)`, slices to `limit`, and then applies `min_score` to the reranked score.

The service has no public port and does not mount `rag-uploads` or consume RabbitMQ.

## Answer Flow

The public `POST /answer` handler validates `X-Tenant-ID` and the JSON body (including the optional `document_ids` list of `1..50` UUIDs, optional `metadata_filter` flat scalar object, optional `min_score` in `0.0..1.0`, optional `mode` in `{"semantic", "hybrid"}`, and optional `rerank` boolean, which Go validates and forwards), then calls the private Python service. That service reuses the search flow—applying `mode`, `rerank`, `d.id = ANY(%(document_ids)s)`, `d.metadata @> %(metadata_filter)s::jsonb`, and the `min_score` threshold alongside the tenant and completion filters—to retrieve up to `min(limit, ANSWER_CONTEXT_CHUNKS)` tenant-scoped chunks before invoking the LLM. If nothing passes those filters, it returns `{"answer":null,"citations":[]}` without calling a model. Otherwise it numbers the chunks, sends them to the deployment's configured OpenAI-compatible chat-completion provider, and accepts the answer only when every `[n]` reference maps to a supplied chunk. Citations are rebuilt from the retrieved `SearchResult` values (including `page_start` and `page_end` from `document_chunks`), so the model cannot introduce document metadata.

The provider is selected for the whole deployment, either a local OpenAI-compatible server or an external API. There is no per-request or per-tenant provider selection and no automatic fallback. External mode sends the query and retrieved chunks to that provider. The LLM is not part of `/readyz`, so a provider outage does not disable `/search`; `POST /answer` returns `503 service_unavailable` until the provider is available again.

## Document Status, Metadata, Retry, and Deletion Flow

`GET /documents` and `GET /documents/{document_id}` return `metadata` (`{}` when unset) and a `pipeline_status` computed from the row in `documents` and the three per-document tasks in `tasks`. `GET /documents` also accepts an optional `?metadata=<json>` query parameter (non-empty flat scalar JSON object) to filter documents via `metadata @> ...::jsonb`, while `PATCH /documents/{document_id}` replaces `metadata` in any pipeline state (`processing`, `ready`, or `failed`):

- `document.parse` — created at upload time, transitions from `queued` to `completed` (or `failed`).
- `document.chunk` — created by the parser when it completes, transitions from `queued` to `completed` (or `failed`).
- `document.embed` — created by the chunker when it completes, transitions from `queued` to `completed` (or `failed`).

The aggregate status follows this priority:

1. **Failed**: if `documents.status = failed` or any of the three tasks is `failed`. The response `error_message` comes from the document error when present, otherwise from the first failed stage in parse/chunk/embed order.
2. **Ready**: if `documents.status = completed` and all three tasks are `completed`.
3. **Processing**: every other state, including a pending upload, a completed document waiting for chunking, or a completed chunk waiting for embedding.

`POST /documents/{document_id}/retry` lets a tenant re-queue the first failed stage of a failed document. The repository determines whether parse, chunk, or embed failed, resets that task to `queued` (clearing `attempts` and `error_message`), removes any downstream tasks that would be re-created by normal processing, and upserts the corresponding outbox event to `pending`. The endpoint returns `404 {"error":"document_not_found"}` for missing or foreign documents, `409 {"error":"document_processing"}` while the pipeline is active, and `409 {"error":"document_already_ready"}` when the document is already ready. Retrying a ready document is an error because the pipeline has already produced the embeddings required for search.

The outbox dispatcher sweeps stale `processing` tasks before each claim. Any task whose `updated_at` is older than `TASK_PROCESSING_TIMEOUT` is marked `failed` with the error message `"task processing timed out"`; for `document.parse` tasks the parent document is also marked `failed`. This makes stuck work visible and retryable through `POST /documents/{document_id}/retry`.

Unrecoverable outbox events (malformed payload, unknown event type, or unsupported event version) are marked `failed` instead of retrying forever. In the same transaction, the dispatcher marks the associated active task `failed` (and the parent document for `document.parse` events), preserving `last_error` so operators can inspect the failure and tenants can recover via `POST /documents/{document_id}/retry`, which resets the outbox event back to `pending`. Transient publish errors (for example, RabbitMQ outages) continue to return to `pending` with exponential backoff.

`DELETE /documents/{document_id}` first verifies that the document belongs to the caller and that its `pipeline_status` is terminal. If the document is still `processing`, the API returns `409 {"error":"document_processing"}` and leaves the document and its tasks intact. If the document is `ready` or `failed`, the repository deletes the row from `documents`; the schema cascades the deletion to `tasks`, `outbox_events`, `document_pages`, `document_chunks`, and `document_embeddings`. The handler then attempts to delete the stored document file using a short detached timeout; a missing file or filesystem error is logged but does not change the `204 No Content` response.

## State Semantics

- `documents.status = completed` means document parsing and unit persistence finished. It does not mean chunking or embedding finished.
- A `document.chunk` task with `status = completed` means chunks were persisted.
- A `document.embed` task with `status = completed` means embeddings were persisted.
- Search only returns chunks from completed documents whose `document.embed` task is `completed`, whose embedding model/version match the configured search model, and whose tenant matches `X-Tenant-ID`.
- An outbox event with `status = published` means the event left the outbox; it does not mean the worker completed the task. A `document.embed` outbox event may be `pending`, `processing`, or `published` while the embedder is running.
- A duplicate parser event is safe through `task_id` idempotency.
- A duplicate chunker event is safe for a terminal chunk task and does not insert a second chunk set. Chunker completion creates the embedding task and outbox event atomically in the same transaction.
- A duplicate embedder event is safe for a terminal embed task and does not insert a second embedding set.
- Delivery is at least once. A terminal duplicate event is acknowledged without duplicating rows.
- Duplicate uploads with the same `checksum_sha256` within the same tenant are rejected atomically by PostgreSQL with `409 duplicate_document` (including the existing `document_id`), without creating duplicate rows or leaving orphaned files on disk. Different tenants can upload the same document independently.
- Recovery of a worker interruption that leaves a task in `processing` is handled by the dispatcher's stale-task sweep. Tasks older than `TASK_PROCESSING_TIMEOUT` are marked `failed`, and `document.parse` tasks also fail their parent document. The client can then retry through `POST /documents/{document_id}/retry`.

## Observability

- **Request correlation (`X-Request-ID`)**: The outer Go middleware (`observability.Middleware`) and `services/search` HTTP middleware validate incoming `X-Request-ID` headers (trimmed printable ASCII `0x21..0x7E`, `1..128` bytes, otherwise replaced with a UUID v4), echo the resolved ID in the response header, and propagate it from `internal/search` and `internal/answer` clients to `services/search`.
- **Structured JSON logs**: Both HTTP services emit one JSON log line per request (`request_id`, `method`, normalized `route`/`path`, `status`, `duration_ms`). On the Go API, `auth.RequireTenant` records the authenticated `tenant_id` in a request-scoped context recorder so the outer middleware includes `tenant_id` in logs without altering middleware order. Secret headers, API keys, query strings, and chunk text are never logged.
- **Prometheus metrics (`GET /metrics`)**: Both services serve `text/plain; version=0.0.4; charset=utf-8` with low-cardinality route labels (UUID document IDs normalize to `/documents/{id}` and `/documents/{id}/retry`, `/admin/*` collapses admin paths, and unknown paths map to `other`; `/metrics` scrapes are excluded from HTTP request counters and logs).
  - Go API `GET /metrics` is protected with `admin.RequireAdmin` (`ADMIN_API_KEY`) and exposes `rag_api_http_requests_total`, `rag_api_http_request_duration_seconds`, `rag_api_outbox_events_total` (`published` / `retry` / `failed`), and `rag_api_stale_tasks_failed_total`.
  - `services/search` `GET /metrics` is internal and unauthenticated (matching `/healthz` and `/readyz`) and exposes `rag_search_http_requests_total`, `rag_search_http_request_duration_seconds`, `rag_search_llm_requests_total` (`ok` / `invalid_citations` / `error`), `rag_search_llm_duration_seconds`, `rag_search_rerank_requests_total` (`ok` / `error`), and `rag_search_rerank_duration_seconds`.
