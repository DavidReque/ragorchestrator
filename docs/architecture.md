# Architecture

RAG Orchestrator accepts a PDF synchronously, persists its metadata and processing task in PostgreSQL, and uses an outbox dispatcher to publish asynchronous work through RabbitMQ.

## Repository Layout

| Path | Responsibility |
| --- | --- |
| `cmd/api/` | Loads configuration, wires dependencies, starts the HTTP server, and handles shutdown. |
| `internal/config/` | Environment configuration, defaults, and validation. |
| `internal/upload/` | Upload validation, persistence orchestration, and `POST /upload`. |
| `internal/status/` | Liveness and readiness endpoints. |
| `internal/processing/` | Event contracts, RabbitMQ publisher, and outbox dispatcher. |
| `internal/http/` | HTTP router composition. |
| `internal/storage/` | Local PDF storage, signature validation, and 25 MB default size validation. |
| `internal/store/` | PostgreSQL models and transactional repository operations. |
| `db/migrations/` | Versioned schema for tenants, documents, tasks, pages, chunks, and outbox events. |
| `workers/parser/` | Extracts PDF content, persists pages, and creates chunking work. |
| `workers/chunker/` | Reads persisted pages and writes `document_chunks`. |
| `deployments/docker/` | Local Compose stack and API image. |
| `deployments/k8s/` | Kubernetes resources for the API and workers. |

## Local Services

| Service | Role | Local contract |
| --- | --- | --- |
| `postgres` | Stores tenants, documents, pages, tasks, chunks, and outbox events. | Port `5432` |
| `rabbitmq` | Carries document-processing events. | AMQP `5672`; management UI `15672` |
| `migrate` | Applies migrations before application services start. | Uses local PostgreSQL |
| `api` | Exposes upload and health endpoints and runs the outbox dispatcher. | HTTP `8080` |
| `parser` | Extracts pages and creates chunking work. | Shares `rag-uploads` with the API |
| `chunker` | Reads pages from PostgreSQL and persists chunks. | Does not mount `rag-uploads` |

## Processing Flow

```mermaid
flowchart TB
    Client["Client: POST /upload"] --> API["Go API"]
    API --> Storage[("Shared uploads volume")]
    API --> DB[("PostgreSQL")]
    DB --> Dispatcher["Outbox dispatcher"]
    Dispatcher --> RabbitMQ["RabbitMQ"]
    RabbitMQ --> Parser["Parser worker"]
    Storage -.-> Parser
    Parser --> DB
    DB --> Dispatcher
    RabbitMQ --> Chunker["Chunker worker"]
    Chunker --> DB
```

The upload responds with `201` only after one PostgreSQL transaction has stored the document, process task, and `document.process` outbox row. RabbitMQ is not contacted during the upload.

The dispatcher leases pending outbox rows, publishes them with publisher confirms, and marks them `published` only after confirmation. Failed publishes return to `pending` with exponential backoff. Delivery is at least once, so workers must handle duplicate events idempotently.

The parser reads the uploaded PDF from the shared volume, persists document pages, and in the same transaction marks the process task and document complete while creating one `document.chunk` task and outbox event. The chunker reads those pages from PostgreSQL and persists `document_chunks` before acknowledging the event.

## State Semantics

- `documents.status = completed` means PDF parsing and page persistence finished. It does not mean chunking finished.
- A `document.chunk` task with `status = completed` means chunks were persisted.
- An outbox event with `status = published` means the event left the outbox; it does not mean the worker completed the task.
- A duplicate parser event is safe through `task_id` idempotency.
- A duplicate chunker event is safe for a terminal chunk task and does not insert a second chunk set.
- Recovery of a worker interruption that leaves a task in `processing` is outside the local acceptance flow.
