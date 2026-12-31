# Configuration

The API reads configuration from environment variables. Docker Compose supplies the local values; Kubernetes supplies non-secret values through `rag-config` and credentials through `rag-secrets`.

## API Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `HTTP_ADDR` | `:8080` | HTTP listen address. |
| `DATABASE_URL` | empty | PostgreSQL connection URL. Required at runtime. |
| `RABBITMQ_URL` | empty | RabbitMQ connection URL. Required at runtime. |
| `RABBITMQ_EXCHANGE` | empty | RabbitMQ exchange name. |
| `RABBITMQ_QUEUE` | empty | Parser queue name. |
| `RABBITMQ_ROUTING_KEY` | `document.process` | Parser event routing key. |
| `RABBITMQ_CHUNK_QUEUE` | `document-chunking` | Chunker queue name. |
| `RABBITMQ_CHUNK_ROUTING_KEY` | `document.chunk` | Chunker event routing key. |
| `UPLOAD_DIR` | empty | Directory used for uploaded documents (`PDF`, `DOCX`, `XLSX`, `PPTX`, `HTML`, `MD`, `TXT`). |
| `MAX_UPLOAD_BYTES` | `26214400` | Maximum upload size, 25 MiB by default. Unsupported formats return `415 unsupported_media_type`; invalid/corrupt/zip-bomb/non-UTF-8 files return `400 invalid_file`. |
| `OUTBOX_POLL_INTERVAL` | `1s` | Dispatcher polling interval. |
| `OUTBOX_BATCH_SIZE` | `10` | Maximum events claimed per poll. |
| `OUTBOX_LEASE` | `30s` | Duration of an outbox processing lease. |
| `SEARCH_SERVICE_URL` | `http://search:8090` | Base URL of the internal search service. |
| `SEARCH_SERVICE_TIMEOUT` | `15s` | Timeout for each internal search call. |
| `ANSWER_SERVICE_TIMEOUT` | `60s` | Timeout for the total duration of each internal answer call (including SSE streaming); must exceed `LLM_TIMEOUT`. |
| `ADMIN_API_KEY` | empty | Bearer token for `/admin/*` endpoints. Required to create tenants and issue API keys. |
| `TASK_PROCESSING_TIMEOUT` | `5m` | Maximum age of a `processing` task before the dispatcher marks it failed. |
| `RATE_LIMIT_UPLOAD_PER_MINUTE` | `30` | Maximum `POST /upload` requests per tenant per UTC minute, shared across API replicas. `0` disables the limit. |
| `RATE_LIMIT_SEARCH_PER_MINUTE` | `120` | Maximum `POST /search` requests per tenant per UTC minute, shared across API replicas. `0` disables the limit. |
| `RATE_LIMIT_ANSWER_PER_MINUTE` | `20` | Maximum `POST /answer` requests per tenant per UTC minute, shared across API replicas. `0` disables the limit. |

Durations must use Go duration syntax such as `1s` or `500ms`. Numeric limits and durations must be greater than zero.

### Authentication and tenant API keys

All public API calls (`/upload`, `/documents`, `/documents/{document_id}`, `/documents/{document_id}/retry`, `/search`, `/answer`) require `Authorization: Bearer <tenant_api_key>`. The API key is generated once via `POST /admin/tenants/{tenant_id}/keys` and is stored only as its `SHA-256` hash in PostgreSQL. The `X-Tenant-ID` header is optional and, when present, must match the tenant ID associated with the bearer key.

The operator creates tenants and keys through `/admin/*`, which requires `Authorization: Bearer <ADMIN_API_KEY>`. The local Compose stack sets `ADMIN_API_KEY` to a development-only value (`dev-admin-key`); production deployments must set it through an environment variable or Kubernetes Secret.

## Worker Variables

The parser and chunker use the following runtime settings in the local stack:

| Variable | Local value | Worker |
| --- | --- | --- |
| `PARSER_MAX_ATTEMPTS` | `3` | Parser |
| `PARSER_VERSION` | `parser-v2` | Parser |
| `CHUNK_SIZE_CHARS` | `4000` | Parser and chunker |
| `CHUNK_OVERLAP_CHARS` | `400` | Parser and chunker |
| `CHUNKER_MAX_ATTEMPTS` | `3` | Chunker |
| `CHUNKER_VERSION` | `structure-v1` | Parser and chunker |

`PARSER_VERSION` is a passive metadata label recorded in `documents.parser_version`; changing it does not switch extraction logic at runtime. `CHUNKER_VERSION` selects the chunking strategy at runtime: `structure-v1` is the default structure-aware Markdown chunker, and `chars-v1` remains supported for A/B comparison and legacy payloads.

### Optional OCR Variables (Parser)

OCR is disabled by default (`OCR_ENABLED=false`) and packaged separately in `workers/parser/Dockerfile.ocr` so the base parser image stays lightweight. All seven variables are validated strictly at parser startup even when `OCR_ENABLED=false`.

| Variable | Default | Validation / Purpose |
| --- | --- | --- |
| `OCR_ENABLED` | `false` | Strict boolean (`true`/`1`/`yes` or `false`/`0`/`no`). When `true`, requires `tesseract` and configured language data at startup and enables AMQP heartbeat keepalive. |
| `OCR_ENGINE` | `tesseract` | Only `tesseract` is supported (case-insensitive, normalized to lowercase). |
| `OCR_LANGUAGES` | `eng+spa` | `1..64` chars matching `^[A-Za-z0-9_]+(\+[A-Za-z0-9_]+)*$` (no CLI flags or spaces). |
| `OCR_DPI` | `200` | Integer `72..400`. Clamped automatically when rendered pixmaps would exceed `16,000,000` pixels. |
| `OCR_MAX_PAGES_PER_DOC` | `20` | Integer `1..500`. Documents exceeding this scanned-page count fail fast before invoking OCR. |
| `OCR_PAGE_TIMEOUT_SECONDS` | `15` | Integer `1..120`. Per-page Tesseract timeout. |
| `OCR_DOC_TIMEOUT_SECONDS` | `240` | Integer `10..1800`, must be `>= OCR_PAGE_TIMEOUT_SECONDS`. Keep below `TASK_PROCESSING_TIMEOUT` (default `5m`) so oversized OCR jobs fail cleanly before stale-task recovery sweeps them. |

## Search Service Variables

The internal Python search service loads the query embedding model before serving traffic:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SEARCH_HTTP_ADDR` | `:8090` | Internal HTTP listen address. |
| `DATABASE_URL` | empty | PostgreSQL connection URL. Required at runtime. |
| `DB_POOL_MIN_SIZE` | `1` | Minimum pooled PostgreSQL connections per replica (`1..100`). |
| `DB_POOL_MAX_SIZE` | `10` | Maximum pooled PostgreSQL connections per replica (`DB_POOL_MIN_SIZE..100`). |
| `DB_POOL_TIMEOUT` | `5s` | Maximum wait time for a pooled PostgreSQL connection; accepts seconds with an optional `s` suffix. |
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Query embedding model. |
| `EMBEDDING_DIMENSIONS` | `384` | Required embedding dimension; must match `vector(384)`. |
| `EMBEDDER_VERSION` | `sentence-transformers-v1` | Embedding version expected in `document_embeddings`. |
| `SENTENCE_TRANSFORMERS_HOME` | `/opt/model-cache` | Local model cache baked into the image. |
| `LLM_BACKEND` | empty | `local` or `external`; set it together with the base URL and model to enable answers. |
| `LLM_BASE_URL` | empty | OpenAI-compatible base URL, for example `http://ollama:11434/v1`. |
| `LLM_MODEL` | empty | Chat-completion model name. |
| `LLM_API_KEY` | empty | Optional bearer token; required when `LLM_BACKEND=external`. |
| `LLM_TIMEOUT` | `50s` | Provider request timeout; accepts seconds with an optional `s` suffix. |
| `ANSWER_CONTEXT_CHUNKS` | `5` | Deployment cap on retrieved chunks, valid `1..10`. |
| `ANSWER_NEIGHBOR_WINDOW` | `0` | Adjacent chunk expansion radius around each reserved answer seed (`0..2`), validated even when no LLM is configured. `0` disables neighbor lookups while still deduplicating and fusing adjacent retrieved seeds. |
| `ANSWER_MAX_CONTEXT_CHARS` | `16000` | Total character budget for assembled answer context (`1000..100000`), validated even when no LLM is configured. Reserves seeds before expanding neighbors and truncates the top seed cleanly if it alone exceeds the budget. |
| `RERANK_MODEL` | empty | Optional `CrossEncoder` model name to enable `rerank: true` (for example `cross-encoder/ms-marco-MiniLM-L-6-v2`). |
| `RERANK_MAX_CANDIDATES` | `50` | Maximum first-stage candidates passed to the cross-encoder (`1..100`). |

Set `LLM_BACKEND`, `LLM_BASE_URL`, and `LLM_MODEL` together to enable `POST /answer`; leave them empty to keep search only. `LLM_BACKEND=local` calls a local OpenAI-compatible server and does not require a key. `LLM_BACKEND=external` requires `LLM_API_KEY`. The service calls `<LLM_BASE_URL>/chat/completions`, so include any provider path such as `/v1` in the base URL.

The provider is chosen per deployment, not per tenant or request. External mode sends the query and retrieved chunks to that provider; local mode keeps them in the deployment network. There is no silent fallback: if the provider is unavailable, `POST /answer` returns `503 service_unavailable`. Do not commit `LLM_API_KEY`; supply it through the environment or a Kubernetes Secret.

Set `RERANK_MODEL` (for example `cross-encoder/ms-marco-MiniLM-L-6-v2`) to load the local `CrossEncoder` model at startup and serve requests with `"rerank": true`. When `RERANK_MODEL` is empty, the cross-encoder is not loaded into memory, `/readyz` remains unaffected, and requests sending `"rerank": true` return `503 service_unavailable`. `RERANK_MAX_CANDIDATES` (`1..100`, default `50`) caps the expanded first-stage candidate pool before reranking and is validated on startup even when `RERANK_MODEL` is empty. The Docker image pre-caches `cross-encoder/ms-marco-MiniLM-L-6-v2` in `SENTENCE_TRANSFORMERS_HOME` (`/opt/model-cache`) so reranking works offline (`HF_HUB_OFFLINE=1`).

Local example:

```text
LLM_BACKEND=local
LLM_BASE_URL=http://ollama:11434/v1
LLM_MODEL=llama3.1
```

External example (set `LLM_API_KEY` through the environment or a Secret, never in committed YAML):

```text
LLM_BACKEND=external
LLM_BASE_URL=https://api.example.com/v1
LLM_MODEL=example-chat-model
LLM_API_KEY=<set-by-operator>
```

The search service does not use RabbitMQ or `rag-uploads`. In Kubernetes, `DATABASE_URL`, the optional `LLM_API_KEY`, and the optional `ADMIN_API_KEY` come from `rag-secrets`; non-secret settings come from `rag-config`, and the API resolves the service at `http://rag-search:8090`. The service has no public ingress or host port.

## Local Credentials and Ports

Compose uses development-only credentials:

- PostgreSQL: `rag` / `rag`, database `rag`
- RabbitMQ: `rag` / `rag`, virtual host `/`

From the host, PostgreSQL is available on `5432`, RabbitMQ AMQP on `5672`, RabbitMQ management on `15672`, and the API on `8080`. Internal containers use `postgres:5432` and `rabbitmq:5672`.

Do not use these credentials in production. Do not print or commit secret values.

## Integration Database

`make test-integration` and `go test ./...` use `TEST_DATABASE_URL` when set, otherwise `DATABASE_URL`. The URL must point to a PostgreSQL database reachable from the host, for example:

```text
postgres://rag:rag@localhost:5432/rag?sslmode=disable
```
