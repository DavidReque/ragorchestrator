<div align="center">
  <h1>RAG Orchestrator</h1>
  <p>Reliable multiformat document ingestion and asynchronous processing for RAG systems.</p>
</div>

<p align="center">
  <img alt="Go" src="https://img.shields.io/badge/Go-1.25-00ADD8?logo=go&logoColor=white">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white">
  <img alt="RabbitMQ" src="https://img.shields.io/badge/RabbitMQ-3.13-FF6600?logo=rabbitmq&logoColor=white">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker_Compose-supported-2496ED?logo=docker&logoColor=white">
</p>

<p align="center">
  <a href="#get-started">Get Started</a> |
  <a href="#architecture">Architecture</a> |
  <a href="#documentation">Documentation</a> |
  <a href="#local-deployment">Local Deployment</a>
</p>

<details open>
<summary><b>Table of Contents</b></summary>

- [What is RAG Orchestrator?](#what-is-rag-orchestrator)
- [Key Capabilities](#key-capabilities)
- [Architecture](#architecture)
- [Get Started](#get-started)
- [Local Deployment](#local-deployment)
- [Kubernetes Deployment](#kubernetes-deployment)
- [Documentation](#documentation)
- [Development](#development)

</details>

## What is RAG Orchestrator?

RAG Orchestrator is a small, event-driven document ingestion service. It accepts multiformat document uploads (`PDF`, `DOCX`, `XLSX`, `PPTX`, `HTML`, `MD`, and `TXT`), validates their content and stores them, records processing state in PostgreSQL, and publishes reliable processing events through RabbitMQ.

The system separates responsibilities into a Go API, a multiformat parser worker (with optional isolated Tesseract OCR), an independent structure-aware chunker worker, an embedder worker, and a private Python search and answer service. PostgreSQL outbox events make the upload path resilient to temporary RabbitMQ outages, while task identifiers make worker retries safe.

## Key Capabilities

- **Reliable multiformat ingestion**: validates files by content (`PDF`, `DOCX`, `XLSX`, `PPTX`, `HTML`, `MD`, `TXT` with OOXML zip-bomb caps and strict UTF-8 validation), stores the document, metadata (including optional flat key-value `metadata`), processing task, and outbox event in one transaction; deduplicates uploads per tenant by `checksum_sha256` and rejects duplicates with `409 {"error":"duplicate_document","document_id":"<uuid>"}` while cleaning up the extra file.
- **Asynchronous processing**: the API returns `201` after persistence; parsing and chunking happen in independent workers.
- **Structured document extraction & optional OCR**: the parser (`parser-v2`) routes formats via `ParserRouter` to normalized Markdown units in `document_pages`—including native PDF GFM tables, typographic headings, multi-column reading order, and repeated margin filtering with PyMuPDF—plus opt-in offline Tesseract OCR (`workers/parser/Dockerfile.ocr`, `OCR_ENABLED=false` by default) for scanned PDFs.
- **Structure-aware chunking**: the chunker (`structure-v1` by default, with `chars-v1` preserved for A/B testing) reads persisted pages and `document_pages.metadata` from PostgreSQL, preserves Markdown headings and GFM tables (repeating headers across row-split tables), isolates `sheet`/`slide` units, and writes `document_chunks` without mounting the upload volume.
- **Local embedding**: the embedder reads chunks from PostgreSQL, generates vectors with a local `sentence-transformers/all-MiniLM-L6-v2` model, and writes `document_embeddings` without mounting the upload volume.
- **Semantic and hybrid search**: `POST /search` returns the closest chunks (including `page_start` and `page_end`) for a tenant using cosine similarity (`mode: "semantic"`, default) or combined vector + PostgreSQL full-text search via normalized RRF (`mode: "hybrid"`), with optional `document_ids` (`1..50` UUIDs), `metadata_filter` (flat key-value exact JSONB `@>` match), `min_score` (`0.0..1.0`), and `rerank` (`true`/`false`, default `false`) cross-encoder reranking; query embedding and optional reranking run in the private Python service.
- **Grounded answers**: `POST /answer` retrieves tenant chunks (with optional `mode`, `document_ids`, `metadata_filter`, `min_score` in `0.0..1.0`, and `rerank`) and asks the deployment's configured local or external LLM for an answer with verifiable source citations including `page_start` and `page_end`, supporting optional SSE token streaming (`stream: true`).
- **At-least-once delivery**: the outbox dispatcher leases, publishes, retries, and reschedules events with exponential backoff.
- **Idempotent retries**: duplicate process and chunk events do not create duplicate terminal work.
- **Document status, metadata, retry, and lifecycle management**: `GET /documents` (with optional `?metadata=<json>` containment filter) and `GET /documents/{document_id}` expose `metadata` and per-tenant pipeline status (`processing`, `ready`, `failed`) derived from the document and its `document.parse`, `document.chunk`, and `document.embed` tasks. `PATCH /documents/{document_id}` replaces a document's `metadata` in any state. `POST /documents/{document_id}/retry` re-queues the failed stage (parse, chunk, or embed) for a failed document. `DELETE /documents/{document_id}` removes terminal documents and their stored file; active documents return `409 document_processing`.
- **Stale task timeout recovery**: the outbox dispatcher marks tasks stuck in `processing` longer than `TASK_PROCESSING_TIMEOUT` as failed, so they can be retried through the API.
- **Per-tenant rate limiting**: `POST /upload`, `POST /search`, and `POST /answer` are limited per tenant per UTC minute (configurable, shared across replicas through PostgreSQL). Excess requests return `429 {"error":"rate_limited"}` with a `Retry-After` header in seconds.
- **Operational observability**: `X-Request-ID` correlation across the Go API and `services/search`, single-line JSON HTTP logs (without logging API keys, queries, or chunk content), and Prometheus 0.0.4 `/metrics` endpoints (`ADMIN_API_KEY`-protected on the Go API; internal on `services/search`).
- **Local and Kubernetes deployment**: Docker Compose supports local development; Kubernetes manifests deploy the API and workers independently.

## Architecture

```mermaid
flowchart TB
    Client["Client<br/>POST /upload<br/>GET /documents<br/>GET /documents/{id}<br/>PATCH /documents/{id}<br/>POST /documents/{id}/retry<br/>DELETE /documents/{id}<br/>POST /search<br/>POST /answer"] --> API["Go API"]
    API --> Storage[("Shared document storage")]
    API --> DB[("PostgreSQL")]
    API --> Search["Search service"]
    Search --> DB
    Search --> LLM["LLM provider<br/>local or external"]
    DB --> Dispatcher["Outbox dispatcher"]
    Dispatcher --> RabbitMQ["RabbitMQ"]
    RabbitMQ --> Parser["Parser worker"]
    Storage -.-> Parser
    Parser --> DB
    RabbitMQ --> Chunker["Chunker worker"]
    Chunker --> DB
    RabbitMQ --> Embedder["Embedder worker"]
    Embedder --> DB
```

### Processing Flow

1. The operator creates a tenant and API key through `POST /admin/tenants` and `POST /admin/tenants/{tenant_id}/keys` using the configured `ADMIN_API_KEY`. The client then uploads a supported document (`PDF`, `DOCX`, `XLSX`, `PPTX`, `HTML`, `MD`, or `TXT`) with `Authorization: Bearer <tenant_api_key>` to `POST /upload`.
2. The API validates the tenant and file content, stores the file, and commits the document, process task, and `document.process` outbox row. If the tenant already has a document with the same `checksum_sha256`, the API deletes the newly stored file and responds `409 {"error":"duplicate_document","document_id":"<uuid>"}`.
3. The dispatcher publishes the event to RabbitMQ after leasing it from PostgreSQL.
4. The parser extracts normalized Markdown units (`parser-v2`, plus optional offline OCR when running `parser-ocr`), persists `document_pages`, completes the process task, and creates one `document.chunk` task and outbox event in the same transaction.
5. The chunker reads pages and page metadata from PostgreSQL, persists `structure-v1` (or `chars-v1`) chunks, completes the chunk task, creates one `document.embed` task and outbox event in the same transaction, and acknowledges the event.
6. The embedder reads chunks from PostgreSQL, generates vectors with a local model, persists `document_embeddings`, completes the embed task, and acknowledges the event.
7. The client calls `POST /search` with `Authorization: Bearer <tenant_api_key>`; the API delegates to the private search service, which embeds the query and ranks the tenant's completed chunks by cosine similarity (`mode: "semantic"`, default) or normalized RRF over vector + full-text matches (`mode: "hybrid"`).
8. The client calls `POST /answer` with `Authorization: Bearer <tenant_api_key>`; the API delegates to the same private service, which retrieves tenant chunks using the requested `mode` and asks the deployment's configured local or external LLM for an answer with source citations.

The upload responds with `201` after the database commit. It does not wait for RabbitMQ, parsing, chunking, or embedding. See [Architecture](docs/architecture.md) for state semantics and failure behavior.

### Document Status, Metadata, Retry, and Deletion

After uploading (optionally with a `metadata` multipart JSON field containing up to 20 flat scalar `string`/`number`/`boolean` entries), query, filter, or update document metadata:

```bash
curl -s http://localhost:8080/documents/$document_id \
  -H "Authorization: Bearer $tenant_api_key"

curl -s "http://localhost:8080/documents?limit=20&metadata=%7B%22department%22%3A%22legal%22%7D" \
  -H "Authorization: Bearer $tenant_api_key"

curl -s -X PATCH http://localhost:8080/documents/$document_id \
  -H "Authorization: Bearer $tenant_api_key" \
  -H "Content-Type: application/json" \
  -d '{"metadata":{"department":"legal","year":2026}}'
```

`GET /documents` and `GET /documents/{document_id}` include `"metadata": {...}` (`{}` when unset). `PATCH /documents/{document_id}` replaces `metadata` in any state (`processing`, `ready`, or `failed`; `{"metadata":{}}` clears it). `pipeline_status` is `processing` while any stage is active, `ready` when parsing, chunking, and embedding are all completed, and `failed` if the document or any stage fails.

A failed document can be retried:

```bash
curl -i -X POST http://localhost:8080/documents/$document_id/retry \
  -H "Authorization: Bearer $tenant_api_key"
```

`POST /documents/{document_id}/retry` returns `200 OK` with the updated document detail and re-queues the failed stage. It returns `404 {"error":"document_not_found"}` if the document does not belong to the tenant, `409 {"error":"document_processing"}` while the pipeline is still active, and `409 {"error":"document_already_ready"}` if the document is already ready.

Terminal documents can be deleted:

```bash
curl -i -X DELETE http://localhost:8080/documents/$document_id \
  -H "Authorization: Bearer $tenant_api_key"
```

`DELETE` returns `204 No Content` for ready or failed documents, and `409 {"error":"document_processing"}` while the pipeline is still active.

### Tenant Provisioning and Authentication

The API uses per-tenant API keys. The operator creates a tenant and issues a key using the configured `ADMIN_API_KEY`:

```bash
curl -X POST http://localhost:8080/admin/tenants \
  -H "Authorization: Bearer $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"Acme Corp","slug":"acme"}'

curl -X POST http://localhost:8080/admin/tenants/$tenant_id/keys \
  -H "Authorization: Bearer $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"default"}'
```

All public endpoints (`/upload`, `/documents/*`, `/search`, `/answer`) require `Authorization: Bearer <tenant_api_key>`. The optional `X-Tenant-ID` header must match the tenant associated with the bearer key if it is provided.

Per-tenant request limits for `POST /upload`, `POST /search`, and `POST /answer` are configured with `RATE_LIMIT_UPLOAD_PER_MINUTE`, `RATE_LIMIT_SEARCH_PER_MINUTE`, and `RATE_LIMIT_ANSWER_PER_MINUTE`; see [Configuration](docs/configuration.md).

### Semantic and Hybrid Search

Once a document's `document.embed` task is `completed`, query its chunks through the public API:

```bash
curl -X POST http://localhost:8080/search \
  -H "Authorization: Bearer $tenant_api_key" \
  -H "Content-Type: application/json" \
  -d '{"query":"how is the document processed?","limit":5,"document_ids":["'$document_id'"],"metadata_filter":{"department":"legal"},"min_score":0.5,"mode":"hybrid","rerank":true}'
```

`results` contains `document_id`, `filename`, `chunk_index`, `page_start`, `page_end`, `content`, and `score` (in `[0.0, 1.0]`: `1 - cosine distance` in `"semantic"` mode, normalized RRF in `"hybrid"` mode, or sigmoid-normalized cross-encoder score when `rerank: true`). `limit` defaults to `10` and must be between `1` and `50`. The optional `mode` field selects `"semantic"` (default when omitted or `null`) or `"hybrid"`; any other value or non-string type returns `400 {"error":"bad_request"}`. The optional `rerank` boolean (`false` when omitted or `null`; non-booleans return `400 {"error":"bad_request"}`) re-scores an expanded candidate pool with the deployment's configured `RERANK_MODEL` before slicing to `limit` and applying `min_score`, returning `503 {"error":"service_unavailable"}` if `RERANK_MODEL` is unset. The optional `document_ids` array (`1..50` UUIDs, deduplicated in first-seen order) restricts retrieval to those tenant documents; omitting `document_ids` or passing `null` searches across all ready documents of the tenant, while an empty array `[]` or invalid UUID returns `400 {"error":"bad_request"}`. The optional `metadata_filter` object (`1..20` flat scalar keys matching `^[A-Za-z0-9_.-]{1,64}$`, string values `<= 256` runes, finite numbers or booleans, serialized JSON `<= 4096` bytes; `null` or omitted disables filtering while `{}` or invalid values return `400 {"error":"bad_request"}`) restricts retrieval to documents whose `metadata` satisfies PostgreSQL JSONB `@>` containment, combining with `document_ids` via `AND`. The optional `min_score` float (`0.0..1.0`, inclusive; `null` or omitted disables the threshold) filters out retrieved chunks whose score is lower than `min_score`. Results only include completed embeddings for the requested tenant with the configured model and version. Vector ranking uses an HNSW cosine index, so it is approximate rather than an exhaustive exact search.

The Python search service is internal: only the Go API exposes `/search`, and the Python service publishes no host port.

### Grounded Answers

Once a document's `document.embed` task is `completed`, ask for a synthesized answer with sources:

```bash
curl -X POST http://localhost:8080/answer \
  -H "Authorization: Bearer $tenant_api_key" \
  -H "Content-Type: application/json" \
  -d '{"query":"what does the manual say about maintenance?","limit":5,"document_ids":["'$document_id'"],"metadata_filter":{"department":"legal"},"min_score":0.5,"mode":"hybrid","rerank":true}'
```

The response contains an `answer` string with `[n]` citation markers and a `citations` array whose entries include `id`, `document_id`, `filename`, `chunk_index`, `page_start`, `page_end`, `content`, and `score`. `limit` defaults to `5` and must be between `1` and `10`; the deployment can reduce the context further with `ANSWER_CONTEXT_CHUNKS`. You can also pass an optional `mode` (`"semantic"` default when omitted or `null`, or `"hybrid"`; invalid values return `400 {"error":"bad_request"}`), an optional `rerank` boolean (`false` by default; `true` re-scores candidates with `RERANK_MODEL` or returns `503` if unconfigured), an optional `document_ids` array (`1..50` UUIDs) and optional `metadata_filter` object (exact JSONB `@>` containment, combinable with `document_ids` via `AND`) to restrict retrieval and answer synthesis to matching tenant documents, an optional `min_score` (`0.0..1.0`, inclusive) to drop retrieved chunks below the score threshold before calling the model, and an optional `stream` boolean (`false` when omitted or `null`; non-booleans return `400 {"error":"bad_request"}`) to receive Server-Sent Events (`POST /search` rejects `stream` with `400`). If no completed embeddings pass the filters, or the model returns no valid citations, the response is `200` with `{"answer":null,"citations":[]}`.

```json
{
  "answer": "Maintenance is described in section 2. [1]",
  "citations": [
    {
      "id": 1,
      "document_id": "c2c29569-3678-47c6-80dc-b84bc8bdf094",
      "filename": "manual.pdf",
      "chunk_index": 2,
      "page_start": 3,
      "page_end": 4,
      "content": "Chunk text that supports the answer...",
      "score": 0.82
    }
  ]
}
```

To stream tokens as Server-Sent Events (`Content-Type: text/event-stream; charset=utf-8`):

```bash
curl -N -X POST http://localhost:8080/answer \
  -H "Authorization: Bearer $tenant_api_key" \
  -H "Content-Type: application/json" \
  -d '{"query":"what does the manual say about maintenance?","limit":5,"stream":true}'
```

```text
event: delta
data: {"delta":"Maintenance is described "}

event: delta
data: {"delta":"in section 2. [1]"}

event: done
data: {"answer":"Maintenance is described in section 2. [1]","citations":[...]}
```

Each `delta` event carries a non-empty text chunk, `done` carries the final citation-validated payload (`{"answer":null,"citations":[]}` when no chunks match or citations fail validation), and `error` (`{"error":"service_unavailable"}`) is emitted if the upstream LLM stream fails mid-response (pre-stream errors still return standard JSON `400`/`404`/`503`).

Answers remain tenant-scoped, and `/search` is unchanged. Generation uses the provider configured for the whole deployment: an OpenAI-compatible local server or an external API. See [Configuration](docs/configuration.md) for the provider variables and their privacy implications. The Python service still publishes no host port.

### Observability (`X-Request-ID`, JSON Logs, and `/metrics`)

Both the Go API and the internal Python `services/search` service support `X-Request-ID` request correlation, structured single-line JSON HTTP logs on `stdout`, and Prometheus 0.0.4 metrics on `GET /metrics`:

- **`X-Request-ID`**: Incoming headers are trimmed and accepted if they are `1..128` bytes of non-whitespace printable ASCII (`0x21..0x7E`); missing or invalid headers are replaced with a generated UUID v4. The resolved `X-Request-ID` is echoed on every HTTP response and forwarded by the Go `search` and `answer` clients to `services/search`.
- **Structured JSON logs**: Each non-`/metrics` request emits a single-line JSON record (`request_id`, `method`, `route`/`path`, `status`, `duration_ms`, plus `tenant_id` on authenticated Go API requests). Authorization headers, API keys, query text, and document/chunk contents are never logged.
- **Prometheus metrics (`GET /metrics`)**:
  - Go API (`Authorization: Bearer $ADMIN_API_KEY` required, returning `503` when `ADMIN_API_KEY` is unset and `401` on invalid tokens): exposes `rag_api_http_requests_total`, `rag_api_http_request_duration_seconds`, `rag_api_outbox_events_total`, and `rag_api_stale_tasks_failed_total`.
  - `services/search` (internal only, unauthenticated like `/healthz` and `/readyz`): exposes `rag_search_http_requests_total`, `rag_search_http_request_duration_seconds`, `rag_search_llm_requests_total`, `rag_search_llm_duration_seconds`, `rag_search_rerank_requests_total`, and `rag_search_rerank_duration_seconds`.

```bash
curl -s http://localhost:8080/metrics \
  -H "Authorization: Bearer $ADMIN_API_KEY"
```

## Get Started

### Prerequisites

- Docker with Compose
- Go
- Python and `pytest`
- GNU Make and a POSIX shell
- `kubectl` for Kubernetes validation and deployment

On Windows, use Git Bash or WSL with Make, Bash, Python, Go, and Docker available on `PATH`.

### Start the Local Stack

```bash
make compose-up
```

Check API health after the services and migrations are ready:

```bash
curl http://localhost:8080/healthz
```

The API is available at `http://localhost:8080`. The complete PDF upload flow requires a text-bearing `sample.pdf`; follow [Acceptance Testing](docs/acceptance-testing.md).

## Local Deployment

Docker Compose starts these services:

| Service | Responsibility | Host endpoint |
| --- | --- | --- |
| `postgres` | Stores application state and processing results. | `localhost:5432` |
| `rabbitmq` | Carries parser, chunker, and embedder events. | AMQP `5672`, UI `15672` |
| `migrate` | Applies database migrations before workloads start. | Internal service |
| `api` | Serves uploads and health endpoints; runs the dispatcher. | `localhost:8080` |
| `parser` | Extracts normalized Markdown units from supported documents and creates chunking work. | Internal worker |
| `parser-ocr` | Optional `ocr` profile replacing `parser` with offline Tesseract OCR for scanned PDFs. | Internal worker (opt-in) |
| `chunker` | Persists chunks from PostgreSQL pages. | Internal worker |
| `embedder` | Generates embeddings from PostgreSQL chunks. | Internal worker |
| `search` | Embeds queries, ranks chunks, and generates grounded answers. | Internal service, no host port |

Useful commands:

```bash
make compose-up
make logs SERVICE=api
make compose-down
```

The local Compose credentials are development-only: PostgreSQL and RabbitMQ both use `rag` / `rag`. See [Local Development](docs/local-development.md) and [Configuration](docs/configuration.md) for the complete command and environment reference.

## Kubernetes Deployment

The Kubernetes deployment runs the API, parser, chunker, embedder, and search service independently. The API and parser share the `rag-uploads` PVC; the chunker and embedder use PostgreSQL and RabbitMQ; search uses PostgreSQL only and has no public ingress. When answer generation is configured, search also calls a local or external OpenAI-compatible model.

Create `rag-secrets` with `DATABASE_URL` and `RABBITMQ_URL`, validate the manifests, and apply migrations before workloads. If external answer generation is enabled, add an optional `LLM_API_KEY` to the same Secret. Do not print or commit secret values.

The migration ConfigMap is generated from the repository migrations, so the Job uses the same SQL as the Docker Compose migration service.

```bash
kubectl create configmap rag-migrations --from-file=db/migrations/
kubectl apply -f deployments/k8s/migration-job.yaml
kubectl wait --for=condition=complete job/rag-migrations
kubectl apply -f deployments/k8s/config.yaml \
  -f deployments/k8s/api-deployment.yaml \
  -f deployments/k8s/api-service.yaml \
  -f deployments/k8s/parser-deployment.yaml \
  -f deployments/k8s/chunker-deployment.yaml \
  -f deployments/k8s/embedder-deployment.yaml \
  -f deployments/k8s/search-deployment.yaml
```

See [Kubernetes](docs/kubernetes.md) for secret creation, dry-run validation, and storage requirements.

## Documentation

| Guide | Use it for |
| --- | --- |
| [Getting Started](docs/getting-started.md) | Prerequisites and the first local run |
| [Architecture](docs/architecture.md) | Services, events, data flow, and processing states |
| [Local Development](docs/local-development.md) | Make targets, tests, Docker Compose, and cleanup |
| [Configuration](docs/configuration.md) | Environment variables, defaults, queues, and credentials |
| [Kubernetes](docs/kubernetes.md) | Manifest validation and deployment order |
| [Acceptance Testing](docs/acceptance-testing.md) | End-to-end PDF processing in POSIX shells and PowerShell |
| [Search Evaluation](docs/evaluation.md) | Retrieval quality benchmarks (`recall@k` and `MRR`) across search modes |

## Development

Run the unit test suite with:

```bash
make test-unit
```

Run integration tests only after configuring `TEST_DATABASE_URL` or `DATABASE_URL` with a reachable PostgreSQL database:

```bash
make test-integration
```

Run `make help` to list all available targets. For repository structure and implementation boundaries, see [Architecture](docs/architecture.md).

## Repository Layout

```text
cmd/api/              Go API entrypoint
internal/             Go application packages
workers/parser/       Multiformat parser worker, optional OCR Dockerfile, and tests
workers/chunker/      Chunker worker and tests
workers/embedder/     Embedder worker and tests
services/search/      Internal search and grounded-answer service and tests
db/migrations/        Versioned PostgreSQL migrations
deployments/docker/   Docker Compose stack and images
deployments/k8s/      Kubernetes manifests
scripts/              Makefile helper scripts
docs/                 User and operator guides
```
