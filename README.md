# RAG Orchestrator

RAG Orchestrator accepts PDF uploads, records documents and processing tasks in PostgreSQL, and publishes `document.process` and `document.chunk` events through RabbitMQ for the parser and independent chunker workers.

## Repository Layout

- `cmd/api/` — API entrypoint (`main.go`): loads configuration, wires the repository, publisher, upload service, processing dispatcher, and HTTP server, and handles ordered shutdown. Composition only, no business logic.
- `internal/config/` — Environment configuration (`DATABASE_URL`, `RABBITMQ_*`, `UPLOAD_DIR`, `OUTBOX_*`) with defaults and strict validation.
- `internal/upload/` — upload feature, service, validation, persistence orchestration, and `POST /upload` handler.
- `internal/status/` — liveness and readiness endpoints.
- `internal/processing/` — `document.process` and `document.chunk` contracts, RabbitMQ publisher, and Outbox dispatcher.
- `internal/http/` — HTTP router composition only.
- `internal/storage/` — Local filesystem PDF storage (`UPLOAD_DIR`) with PDF signature and 25 MB size validation.
- `internal/store/` — PostgreSQL repository (pgx): `Document`/`Task`/`OutboxEvent` models, the atomic three-row transaction, and the outbox claim/publish/reschedule operations.
- `db/migrations/` — Versioned schema (`000001_init` for tenants/documents/tasks, `000002_outbox` for `outbox_events`, `000003_document_processing` for extracted document pages, `000004_document_chunking` for `document_chunks`), applied by the `migrate` service before the API starts.
- `workers/parser/` — Independent Python worker: `app/` consumes `document.process` events, extracts PDF content, persists document pages, creates the chunking task and outbox event, and acknowledges completed processing, while `tests/` covers the event contract and persistence behavior with pytest.
- `workers/chunker/` — Independent Python worker: `app/` consumes `document.chunk` events from the `document-chunking` queue, reads persisted pages from PostgreSQL, writes `document_chunks`, and acknowledges completed chunking, while `tests/` covers chunking and persistence behavior with pytest. It does not need the `rag-uploads` volume.
- `deployments/docker/` — Local stack (`docker-compose.yml` with postgres, rabbitmq, migrate, api, parser, and chunker) and the API multi-stage `Dockerfile`.
- `deployments/k8s/` — Kubernetes manifests (API, parser, and chunker deployments, Service, shared-uploads PVC). The chunker uses PostgreSQL and RabbitMQ only; it does not mount `rag-uploads`. Secrets (`DATABASE_URL`, `RABBITMQ_URL`) are created separately with `kubectl`.
- `Makefile` — common development, test, build, Docker Compose, PostgreSQL, Kubernetes, and acceptance commands.
- `scripts/` — reusable shell scripts called by the Makefile. They can also be run directly from Git Bash, WSL, or another POSIX shell.
- `docs/superpowers/` — Approved design specs (`specs/`) and implementation plans (`plans/`), one per feature.

## Development Commands

The Makefile is the recommended entry point for local development. Run `make help` to list all targets.

| Command | Purpose |
| --- | --- |
| `make test` | Run the unit test suite. |
| `make test-unit` | Run Go, parser, and chunker unit tests without PostgreSQL integration tests. |
| `make test-integration` | Run database-backed Go, parser, and chunker tests. Requires `TEST_DATABASE_URL` or `DATABASE_URL`. |
| `make build` | Build all Go packages and the `api`, `parser`, and `chunker` Docker images. |
| `make compose-config` | Validate the Docker Compose configuration without starting services. |
| `make compose-up` | Build and start the local stack in the background. |
| `make compose-down` | Stop the local stack and remove its containers. |
| `make compose-restart` | Restart the local stack. |
| `make logs SERVICE=chunker` | Follow logs for the whole stack or for a selected service. |
| `make db-shell` | Open `psql` in the local PostgreSQL container. |
| `make k8s-validate` | Run the Kubernetes client-side dry-run validation. |
| `make acceptance-up` | Start the stack for the documented acceptance flow. |
| `make acceptance-down` | Stop the acceptance stack and remove its volumes. |
| `make clean` | Remove Python caches and Compose volumes. This deletes local development data. |

`make build`, `make compose-*`, `make acceptance-*`, and `make clean` require Docker with Compose. `make k8s-validate` requires `kubectl`. On Windows, use Git Bash or WSL with `make`, Bash, Python, Go, Docker, and `kubectl` available on `PATH`. The integration target fails explicitly when no database URL is configured; it does not start PostgreSQL automatically.

The scripts do not add credentials or print secret values. Kubernetes credentials continue to come from the existing `rag-secrets` Secret, and local Compose credentials remain development-only values.

## Local Architecture

The Docker Compose stack is intended for local development and acceptance testing. The parser and chunker are independent workers: the parser needs the shared upload volume to read the PDF, while the chunker waits for PostgreSQL, RabbitMQ, and migrations at startup, then consumes `document.chunk` events and reads pages from PostgreSQL. Chunker startup does not wait for parser completion.

| Service | Role | Local contract |
| --- | --- | --- |
| `postgres` | Stores tenants, documents, and tasks | PostgreSQL on port `5432` |
| `rabbitmq` | Carries document-processing events | AMQP on port `5672`; management UI at `http://localhost:15672` |
| `migrate` | Applies database migrations before the API starts | Uses the local `postgres` service |
| `api` | Exposes the upload and health endpoints and runs the outbox dispatcher | HTTP on port `8080` |
| `parser` | Extracts PDF content, persists document pages, creates the chunk task and outbox event, and acknowledges document-processing events | Shares uploads with `api` |
| `chunker` | Reads persisted pages from PostgreSQL, creates `document_chunks`, and acknowledges `document.chunk` events | Starts after PostgreSQL, RabbitMQ, and migrations are ready; no `rag-uploads` volume |

The Compose credentials `rag/rag` are development-only credentials for this local stack. They are not production configuration. The API, parser, and chunker use the internal service URLs `postgres:5432` and `rabbitmq:5672`; from the host, PostgreSQL is available on port `5432`, RabbitMQ AMQP on port `5672`, RabbitMQ management on port `15672`, and the API on port `8080`.

## Kubernetes Deployment

The Kubernetes manifests deploy the API, parser, and chunker independently. The API is exposed internally as `rag-api:8080`; the API and parser share uploads at `/var/lib/rag/uploads`, while the chunker uses PostgreSQL and RabbitMQ without that volume.

Before applying the manifests, create the pre-created Secret `rag-secrets` with exactly these keys:

- `DATABASE_URL`
- `RABBITMQ_URL`

Use shell variables for the secret values. Do not print or commit the values:

```text
kubectl create secret generic rag-secrets \
  --from-literal=DATABASE_URL="$DATABASE_URL" \
  --from-literal=RABBITMQ_URL="$RABBITMQ_URL"
```

Validate the manifests with a client-side dry run before applying them. The dry run does not create resources:

```text
kubectl apply --dry-run=client -f deployments/k8s/
```

The database migration Job reads migration files from a pre-created ConfigMap. Generate that ConfigMap from the repository's `db/migrations/` directory; do not hand-write or commit a second SQL copy. The Job reads `DATABASE_URL` from `rag-secrets`, and neither the Job manifest nor the generated ConfigMap command contains credentials.

Release Kubernetes resources in this order:

```text
kubectl create configmap rag-migrations --from-file=db/migrations/
kubectl apply -f deployments/k8s/migration-job.yaml
kubectl wait --for=condition=complete job/rag-migrations
kubectl apply -f deployments/k8s/config.yaml \
  -f deployments/k8s/api-deployment.yaml \
  -f deployments/k8s/api-service.yaml \
  -f deployments/k8s/parser-deployment.yaml \
  -f deployments/k8s/chunker-deployment.yaml
```

The ConfigMap is generated from the repository migrations, so the migration Job runs the same SQL used by the Docker Compose migration service. Apply the API, parser, and chunker Deployments only after `rag-migrations` completes successfully; no SQL or credential values are embedded in the Kubernetes manifests.

The workloads use the development images `rag-api:dev`, `rag-parser:dev`, and `rag-chunker:dev`. The API exposes `/readyz` and `/healthz` probes and is served through a `ClusterIP` Service.

The `rag-uploads` PVC requests `ReadWriteMany` and requires a StorageClass that supports RWX. If shared RWX storage is unavailable, the API and parser must not rely on node-local storage for shared uploads. Production object storage is the next evolution.

## Project Flow

```mermaid
flowchart TB
    Start(["START HERE<br/>Run Docker Compose"])

    subgraph Startup["Container startup"]
        Postgres[(PostgreSQL)]
        RabbitMQ[(RabbitMQ)]
        Migrate["migrate<br/>apply database migrations"]
        Start -->|1. start services| Postgres
        Start -->|1. start services| RabbitMQ
        Postgres -->|2. healthy| Migrate
        Migrate -->|3. completed successfully| API
        Migrate -->|3. completed successfully| Chunker
        RabbitMQ -->|2. healthy| API
        RabbitMQ -->|2. healthy| Parser
        RabbitMQ -->|2. healthy| Chunker
    end

    subgraph Processing["Document processing"]
        Client["4. Client<br/>send PDF"]
        API["5. Go API<br/>POST /upload"]
        Validate["6. Validate tenant<br/>and PDF"]
        Storage[("7. Shared uploads volume<br/>/var/lib/rag/uploads")]
        Outbox[("7b. PostgreSQL<br/>outbox_events")]
        Dispatcher["8. Outbox dispatcher<br/>in the api container"]
        Event["9. document.process<br/>event"]
        Parser["10. Parser worker<br/>extract and persist pages<br/>create chunk task/outbox<br/>then ACK"]
        ChunkEvent["document.chunk<br/>event"]
        Chunker["11. Chunker worker<br/>read pages from PostgreSQL<br/>persist chunks then ACK"]

        Client -->|multipart PDF + X-Tenant-ID| API
        API --> Validate
        Validate -->|store PDF| Storage
        Validate -->|commit document, task,<br/>and outbox row| Outbox
        Validate -->|respond 201 after commit| Client
        Outbox -->|dispatcher polls and leases| Dispatcher
        Dispatcher -->|publish to RabbitMQ| Event
        Event --> RabbitMQ
        RabbitMQ -->|consume| Parser
        Storage -.->|same file path available| Parser
        Parser -->|completion transaction| Outbox
        Outbox -->|dispatcher publishes| ChunkEvent
        ChunkEvent --> RabbitMQ
        RabbitMQ -->|consume| Chunker
        Chunker -.->|read document_pages<br/>write document_chunks| Postgres
    end
```

Start at `START HERE`: run Docker Compose, wait for the dependencies and migrations, then send the PDF to the healthy API. The API persists the document, process task, and `document.process` outbox row, and the dispatcher publishes the event for the parser to consume and acknowledge. Parser completion persists pages and, in the same transaction, creates the `document.chunk` task and outbox row for the independent chunker.

The upload responds `201` only after the transactional commit that stores the PDF metadata, creates the document and task rows, and inserts a `document.process` row into the PostgreSQL `outbox_events` table. A dispatcher embedded in the `api` container polls `outbox_events`, leases rows, publishes them to RabbitMQ, and marks them `published`.

RabbitMQ can be temporarily unavailable: the upload still succeeds, the outbox row stays `pending`, and the dispatcher retries with exponential backoff until the broker is reachable. Delivery is at least once, so a restart or retry can emit a duplicate `document.process` or `document.chunk` message; the parser handles duplicate process events idempotently, and the chunker does not insert another chunk set for an already terminal task. Recovery of a chunk task left in `processing` after a worker interruption is not covered by this acceptance flow. The shared volume makes the uploaded file available to the API and parser; the chunker does not need it.

### Step-by-step

```mermaid
flowchart TD
    A["1. Client<br/>POST /upload<br/>PDF + X-Tenant-ID"] --> B["2. API validates<br/>tenant + PDF"]
    B -->|invalid| R1["Reject<br/>400 / 404 / 413"]
    B -->|valid| C["3. Store PDF<br/>shared volume + checksum"]
    C --> D["4. Build IDs<br/>document_id + task_id<br/>document.process JSON"]
    D --> E["5. Single transaction<br/>documents + tasks queued<br/>+ outbox pending"]
    E -->|rollback| R2["Delete file<br/>return 503"]
    E -->|commit| F["6. Respond 201<br/>status queued"]
    F --> G["7. Dispatcher polls<br/>every 1s, batch up to 10<br/>FOR UPDATE SKIP LOCKED"]
    G --> H["8. Claim<br/>processing<br/>attempts + 1, lease 30s"]
    H --> I["9. Publish to RabbitMQ<br/>with confirms"]
    I -->|NACK or error| J["Reschedule<br/>pending + backoff<br/>1s, 2s, 4s ... 1m"]
    J --> G
    I -->|ACK| K["10. Mark published<br/>published_at"]
    K --> L["11. Parser extracts content<br/>persists pages<br/>creates chunk task/outbox<br/>then ACKs idempotently"]
    I -->|crash before mark| M["Lease expires<br/>republish<br/>duplicate"]
    M --> L
    L --> N["12. Chunker consumes<br/>document.chunk<br/>reads pages from PostgreSQL"]
    N --> O["13. Persist document_chunks<br/>mark chunk task completed<br/>ACK idempotently"]
```

Upload phase (synchronous, ends with `201`):

1. The client sends a multipart PDF with `X-Tenant-ID` to `POST /upload`.
2. The API validates that the tenant is active and that the file is a PDF within the size limit, stores it on the shared uploads volume, and computes its checksum.
3. The API generates `document_id` and `task_id`, and builds the `document.process` event JSON with the same IDs and `storage_path`.
4. A single PostgreSQL transaction inserts the `documents` row, the `tasks` row (`status = queued`, `queued_at = NOW()`), and the `outbox_events` row (`status = pending`, `attempts = 0`). If any insert fails, the whole transaction rolls back and the stored file is deleted.
5. The API responds `201` with `document_id`, `task_id`, and `status = queued`. RabbitMQ is not contacted at this point.

Dispatcher phase (asynchronous, inside the `api` container):

6. Every `OUTBOX_POLL_INTERVAL` (default `1s`), the dispatcher claims a batch (up to `OUTBOX_BATCH_SIZE`, default `10`) of `pending` events whose `available_at` has passed, plus `processing` events with an expired lease, using `FOR UPDATE SKIP LOCKED`. Claimed rows move to `processing` with `attempts + 1` and `locked_until = now + OUTBOX_LEASE` (default `30s`).
7. For each claimed event, the dispatcher deserializes the payload, verifies it is a supported event such as `document.process` or `document.chunk`, and publishes it to RabbitMQ with publisher confirms, reopening the connection automatically if the broker dropped it.
8. Only after the broker confirmation, the event is marked `published` with `published_at`. On any failure (invalid payload, publish error, or failed state update), the event returns to `pending` with `available_at = now + backoff` (exponential `1s, 2s, 4s…` capped at `1m`, retried indefinitely) and a bounded `last_error`.
9. The parser consumes the event, persists pages, and in the same transaction creates one `document.chunk` task plus its `document.chunk` outbox event before ACKing. If the API crashes between publishing and marking, the lease expires and the event is published again; the parser consumes the duplicate idempotently via `task_id`.
10. The chunker consumes `document.chunk` from `document-chunking`, reads `document_pages` from PostgreSQL, and persists the resulting `document_chunks` in one transaction before ACKing.
11. A completed `document.chunk` task means chunks were persisted. Re-delivery is safe: the chunker handles an already completed task without inserting another set of chunks.

### Phase 3 State Semantics

- `documents.status = completed` means PDF parsing and page persistence finished. It does not mean chunking has finished.
- `tasks.task_type = document.chunk` with `status = completed` means chunks were persisted to `document_chunks`.
- `outbox_events.event_type = document.chunk` means chunk work is queued or published for the `document-chunking` worker queue. Its `published` state only means the event left the outbox.
- The parser creates the `document.chunk` task and its `document.chunk` outbox row in the same database transaction that marks the process task and document completed. Delivery is at least once, and duplicate delivery for a terminal task is idempotent. Recovery of a task left in `processing` after worker interruption is outside this local acceptance flow.

## Prerequisites

For the complete acceptance flow, install:

- Docker with Compose
- Go
- Python
- pytest

Place a real text-bearing PDF named `sample.pdf` in the repository root before uploading it. It must contain selectable text and enough content to produce at least one chunk; an empty or scanned-image-only PDF is not sufficient.

Before running either acceptance command block, configure the host shell with `TEST_DATABASE_URL` or `DATABASE_URL` pointing to a PostgreSQL database reachable from the host, for example `postgres://rag:rag@localhost:5432/rag?sslmode=disable`. The Compose environment is not inherited by host commands, and `go test ./...` uses one of these variables for the `internal/store` integration tests.

## Acceptance Flow

After starting the stack with the first command in either block, wait until the `api` service health check reports `healthy` before issuing the upload request. If detached startup has not completed when you reach the upload command, retry the upload after the `api` health check is healthy. The upload initially returns a queued process task; poll the database queries after the upload until the document, process task, and chunk task reach their final states. These commands describe the expected acceptance flow; they are not a report that it has been run.

### POSIX Shell

1. Start the stack:

   ```text
   docker compose -f deployments/docker/docker-compose.yml up --build -d
   ```

2. Insert the local tenant:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "INSERT INTO tenants (name, slug) VALUES ('Local tenant', 'local') ON CONFLICT (slug) DO NOTHING;"
   ```

3. Capture the tenant ID:

   ```text
   tenant_id=$(docker compose -f deployments/docker/docker-compose.yml exec -T postgres psql -U rag -d rag -Atc "SELECT id FROM tenants WHERE slug = 'local';")
   ```

4. Stop the chunker before uploading so parser completion can be observed before chunk acknowledgement:

   ```text
   docker compose -f deployments/docker/docker-compose.yml stop chunker
   ```

   The chunker must remain stopped until the parser task is completed and the `document.chunk` task is visible as `queued`. The chunk outbox event may be `pending`, `processing`, or `published` while the worker is stopped.

5. Upload the sample PDF:

   ```text
   curl -i -X POST http://localhost:8080/upload -H "X-Tenant-ID: $tenant_id" -F "file=@sample.pdf;type=application/pdf"
   ```

6. Poll parser completion while the chunker is stopped. Rerun these queries until the document and parser task are completed and the `document.chunk` task is `queued`:

    ```bash
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, status, page_count, parser_version FROM documents ORDER BY created_at DESC LIMIT 1;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, page_number, left(text_content, 120), metadata FROM document_pages ORDER BY page_number;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_id, event_type, status, attempts, available_at, locked_until, last_error FROM outbox_events WHERE task_id IN (SELECT id FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1)) ORDER BY created_at;"
    ```

    The expected transient state is `documents.status = completed`, the parser task is `completed`, the `document.chunk` task is `queued`, and no chunk rows have been persisted yet because the chunker is stopped. The exact task query is:

    ```sql
    SELECT id, task_type, status, attempts, payload
    FROM tasks
    WHERE document_id = (
        SELECT id FROM documents ORDER BY created_at DESC LIMIT 1
    )
    ORDER BY created_at;
    ```

7. Start the chunker normally:

    ```text
    docker compose -f deployments/docker/docker-compose.yml start chunker
    ```

    Do not restart it yet. Let the worker consume the queued event and complete the chunk task normally.

8. Poll the final processing results. Rerun these queries until the chunk task is completed and chunks exist:

    ```bash
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, status, page_count, parser_version FROM documents ORDER BY created_at DESC LIMIT 1;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, page_number, left(text_content, 120), metadata FROM document_pages ORDER BY page_number;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_id, event_type, status, attempts, available_at, locked_until, last_error FROM outbox_events WHERE task_id IN (SELECT id FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1)) ORDER BY created_at;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, page_start, page_end, char_start, char_end, content_hash, LEFT(text_content, 120) FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT COUNT(*) AS chunk_count, COUNT(DISTINCT chunk_index) AS unique_chunk_indexes, COUNT(*) > 0 AS has_chunks, COUNT(*) = COUNT(DISTINCT chunk_index) AS indexes_are_unique FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1);"
    ```

    The exact chunk query is:

    ```sql
    SELECT document_id, chunk_index, page_start, page_end,
           char_start, char_end, content_hash,
           LEFT(text_content, 120)
    FROM document_chunks
    WHERE document_id = (
        SELECT id FROM documents ORDER BY created_at DESC LIMIT 1
    )
    ORDER BY chunk_index;
    ```

    The expected final states are `documents.status = completed`, the parser task is `completed`, exactly one `document.chunk` task and one `document.chunk` outbox event exist for the document, the chunk task is terminal with `status = completed`, `has_chunks = t`, and `indexes_are_unique = t`.

9. Inspect the API, parser, and chunker logs:

    ```text
    docker compose -f deployments/docker/docker-compose.yml logs api parser chunker
    ```

10. Restart the completed chunker and re-run the chunk queries as an idempotency smoke check:

    ```text
    docker compose -f deployments/docker/docker-compose.yml restart chunker
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, page_start, page_end, char_start, char_end, content_hash, LEFT(text_content, 120) FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT COUNT(*) AS chunk_count, COUNT(DISTINCT chunk_index) AS unique_chunk_indexes, COUNT(*) > 0 AS has_chunks, COUNT(*) = COUNT(DISTINCT chunk_index) AS indexes_are_unique FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1);"
    ```

    Re-run the task query and the two chunk queries after the restart. The terminal `document.chunk` task must remain `completed`, the chunk rows must remain unchanged, and the final query must still show `has_chunks = t` and `indexes_are_unique = t`. This is a restart/idempotency smoke check after successful processing; it does not simulate a worker crash before ACK or prove recovery of a task left in `processing`.

11. Run the Go tests:

    ```text
    go test ./...
    ```

12. Run the parser and chunker tests:

    ```text
    python -m pytest workers/parser/tests -q
    python -m pytest workers/chunker/tests -q
    ```

### PowerShell

1. Start the stack:

   ```powershell
   docker compose -f deployments/docker/docker-compose.yml up --build -d
   ```

2. Insert the local tenant:

   ```powershell
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "INSERT INTO tenants (name, slug) VALUES ('Local tenant', 'local') ON CONFLICT (slug) DO NOTHING;"
   ```

3. Capture the tenant ID:

   ```powershell
   $tenantId = (docker compose -f deployments/docker/docker-compose.yml exec -T postgres psql -U rag -d rag -Atc "SELECT id FROM tenants WHERE slug = 'local';").Trim()
   ```

4. Stop the chunker before uploading so parser completion can be observed before chunk acknowledgement:

   ```powershell
   docker compose -f deployments/docker/docker-compose.yml stop chunker
   ```

   The chunker must remain stopped until the parser task is completed and the `document.chunk` task is visible as `queued`. The chunk outbox event may be `pending`, `processing`, or `published` while the worker is stopped.

5. Upload the sample PDF:

   ```powershell
   curl.exe -i -X POST http://localhost:8080/upload -H "X-Tenant-ID: $tenantId" -F "file=@sample.pdf;type=application/pdf"
   ```

6. Poll parser completion while the chunker is stopped. Rerun these queries until the document and parser task are completed and the `document.chunk` task is `queued`:

    ```powershell
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, status, page_count, parser_version FROM documents ORDER BY created_at DESC LIMIT 1;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, page_number, LEFT(text_content, 120), metadata FROM document_pages ORDER BY page_number;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_id, event_type, status, attempts, available_at, locked_until, last_error FROM outbox_events WHERE task_id IN (SELECT id FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1)) ORDER BY created_at;"
    ```

    The expected transient state is `documents.status = completed`, the parser task is `completed`, the `document.chunk` task is `queued`, and no chunk rows have been persisted yet because the chunker is stopped.

7. Start the chunker normally:

    ```powershell
    docker compose -f deployments/docker/docker-compose.yml start chunker
    ```

    Do not restart it yet. Let the worker consume the queued event and complete the chunk task normally.

8. Poll the final processing results. Rerun these queries until the chunk task is completed and chunks exist:

    ```powershell
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, status, page_count, parser_version FROM documents ORDER BY created_at DESC LIMIT 1;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, page_number, LEFT(text_content, 120), metadata FROM document_pages ORDER BY page_number;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_id, event_type, status, attempts, available_at, locked_until, last_error FROM outbox_events WHERE task_id IN (SELECT id FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1)) ORDER BY created_at;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, page_start, page_end, char_start, char_end, content_hash, LEFT(text_content, 120) FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT COUNT(*) AS chunk_count, COUNT(DISTINCT chunk_index) AS unique_chunk_indexes, COUNT(*) > 0 AS has_chunks, COUNT(*) = COUNT(DISTINCT chunk_index) AS indexes_are_unique FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1);"
    ```

    The expected final states are `documents.status = completed`, the parser task is `completed`, exactly one `document.chunk` task and one `document.chunk` outbox event exist for the document, the chunk task is terminal with `status = completed`, `has_chunks = t`, and `indexes_are_unique = t`.

9. Inspect the API, parser, and chunker logs:

    ```powershell
    docker compose -f deployments/docker/docker-compose.yml logs api parser chunker
    ```

10. Restart the completed chunker and re-run the chunk queries as an idempotency smoke check:

    ```powershell
    docker compose -f deployments/docker/docker-compose.yml restart chunker
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, chunk_index, page_start, page_end, char_start, char_end, content_hash, LEFT(text_content, 120) FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY chunk_index;"
    docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT COUNT(*) AS chunk_count, COUNT(DISTINCT chunk_index) AS unique_chunk_indexes, COUNT(*) > 0 AS has_chunks, COUNT(*) = COUNT(DISTINCT chunk_index) AS indexes_are_unique FROM document_chunks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1);"
    ```

    Re-run the task query and the two chunk queries after the restart. The terminal `document.chunk` task must remain `completed`, the chunk rows must remain unchanged, and the final query must still show `has_chunks = t` and `indexes_are_unique = t`. This is a restart/idempotency smoke check after successful processing; it does not simulate a worker crash before ACK or prove recovery of a task left in `processing`.

11. Run the Go tests:

    ```powershell
    go test ./...
    ```

12. Run the parser and chunker tests:

    ```powershell
    python -m pytest workers/parser/tests -q
    python -m pytest workers/chunker/tests -q
    ```

## Expected Checks

1. Verify the upload response:

   The upload should return HTTP `201` with document and process-task IDs. The initial process-task status is `queued`; poll the document, task, outbox, and chunk queries from the acceptance flow until processing completes.

2. Verify the parser accepted the event:

   The parser logs should show `completed process event task_id=... document_id=... tenant_id=...` after extraction and persistence, before the event is acknowledged. The same parser transaction must create one `document.chunk` task and one `document.chunk` outbox event.

3. Inspect the document row:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, original_filename, status FROM documents ORDER BY created_at DESC LIMIT 1;"
   ```

4. Inspect the task rows:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_type, status, attempts, payload FROM tasks WHERE document_id = (SELECT id FROM documents ORDER BY created_at DESC LIMIT 1) ORDER BY created_at;"
   ```

   Poll until `documents.status = completed`, the parser task is `completed`, the `tasks` row with `task_type = document.chunk` has `status = completed` (`tasks.document.chunk.completed`), and `page_count` matches the number of persisted page rows. A transient `queued` or `processing` status is expected while either worker is working.

5. Inspect the outbox events:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_id, event_type, status, attempts, available_at, locked_until, last_error FROM outbox_events ORDER BY created_at DESC LIMIT 10;"
   ```

   Both the `document.process` and `document.chunk` events should transition to `published` once the dispatcher delivers them to RabbitMQ. `outbox_events.status = published` and the processing statuses are independent states: `published` means the event left the outbox, while `documents.completed` means pages are ready and `tasks.document.chunk.completed` means chunks are persisted.

6. Verify the shared file and rows:

    The uploaded file must exist under `/var/lib/rag/uploads` in both the `api` and `parser` containers; the chunker does not need that volume. Exactly one document row, one parser task, one `document.chunk` task, and one outbox event per event type should exist for this upload. The document and both tasks must be `completed`, there must be one page row per PDF page, `has_chunks = t`, and `indexes_are_unique = t`. A post-completion chunker restart is only a smoke check: the terminal task and chunk rows must remain unchanged and unique. This does not claim recovery from a worker crash before ACK.

## Cleanup

```text
docker compose -f deployments/docker/docker-compose.yml down -v
```

This removes the local Compose containers and volumes, including the development database, RabbitMQ state, and uploaded files.
