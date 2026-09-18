# RAG Orchestrator

RAG Orchestrator accepts PDF uploads, records documents and processing tasks in PostgreSQL, and publishes document-processing events through RabbitMQ for the parser worker.

## Repository Layout

- `cmd/api/` — API entrypoint (`main.go`): loads configuration, wires the repository, publisher, upload service, processing dispatcher, and HTTP server, and handles ordered shutdown. Composition only, no business logic.
- `internal/config/` — Environment configuration (`DATABASE_URL`, `RABBITMQ_*`, `UPLOAD_DIR`, `OUTBOX_*`) with defaults and strict validation.
- `internal/upload/` — upload feature, service, validation, persistence orchestration, and `POST /upload` handler.
- `internal/status/` — liveness and readiness endpoints.
- `internal/processing/` — `document.process` contract, RabbitMQ publisher, and Outbox dispatcher.
- `internal/http/` — HTTP router composition only.
- `internal/storage/` — Local filesystem PDF storage (`UPLOAD_DIR`) with PDF signature and 25 MB size validation.
- `internal/store/` — PostgreSQL repository (pgx): `Document`/`Task`/`OutboxEvent` models, the atomic three-row transaction, and the outbox claim/publish/reschedule operations.
- `db/migrations/` — Versioned schema (`000001_init` for tenants/documents/tasks, `000002_outbox` for `outbox_events`, `000003_document_processing` for extracted document pages), applied by the `migrate` service before the API starts.
- `workers/parser/` — Independent Python worker: `app/` consumes `document.process` events, extracts PDF content, persists document pages, and acknowledges completed processing, while `tests/` covers the event contract and persistence behavior with pytest.
- `deployments/docker/` — Local stack (`docker-compose.yml` with postgres, rabbitmq, migrate, api, parser) and the API multi-stage `Dockerfile`.
- `deployments/k8s/` — Kubernetes manifests (API and parser deployments, Service, shared-uploads PVC). Secrets (`DATABASE_URL`, `RABBITMQ_URL`) are created separately with `kubectl`.
- `docs/superpowers/` — Approved design specs (`specs/`) and implementation plans (`plans/`), one per feature.

## Local Architecture

The Docker Compose stack is intended for local development and acceptance testing:

| Service | Role | Local contract |
| --- | --- | --- |
| `postgres` | Stores tenants, documents, and tasks | PostgreSQL on port `5432` |
| `rabbitmq` | Carries document-processing events | AMQP on port `5672`; management UI at `http://localhost:15672` |
| `migrate` | Applies database migrations before the API starts | Uses the local `postgres` service |
| `api` | Exposes the upload and health endpoints and runs the outbox dispatcher | HTTP on port `8080` |
| `parser` | Extracts PDF content, persists document pages, and acknowledges document-processing events | Shares uploads with `api` |

The Compose credentials `rag/rag` are development-only credentials for this local stack. They are not production configuration. The API and parser use the internal service URLs `postgres:5432` and `rabbitmq:5672`; from the host, PostgreSQL is available on port `5432`, RabbitMQ AMQP on port `5672`, RabbitMQ management on port `15672`, and the API on port `8080`.

## Kubernetes Deployment

The Kubernetes manifests deploy the API and parser independently. The API is exposed internally as `rag-api:8080`, and both workloads share uploads at `/var/lib/rag/uploads`.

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
  -f deployments/k8s/parser-deployment.yaml
```

The ConfigMap is generated from the repository migrations, so the migration Job runs the same SQL used by the Docker Compose migration service. Apply the API and parser Deployments only after `rag-migrations` completes successfully; no SQL or credential values are embedded in the Kubernetes manifests.

The workloads use the development images `rag-api:dev` and `rag-parser:dev`. The API exposes `/readyz` and `/healthz` probes and is served through a `ClusterIP` Service.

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
        RabbitMQ -->|2. healthy| API
        RabbitMQ -->|2. healthy| Parser
    end

    subgraph Processing["Document processing"]
        Client["4. Client<br/>send PDF"]
        API["5. Go API<br/>POST /upload"]
        Validate["6. Validate tenant<br/>and PDF"]
        Storage[("7. Shared uploads volume<br/>/var/lib/rag/uploads")]
        Outbox[("7b. PostgreSQL<br/>outbox_events")]
        Dispatcher["8. Outbox dispatcher<br/>in the api container"]
        Event["9. document.process<br/>event"]
        Parser["10. Parser worker<br/>extract and persist content<br/>then ACK"]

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
    end
```

Start at `START HERE`: run Docker Compose, wait for the dependencies and migrations, then send the PDF to the healthy API. The API persists the document, task, and outbox row, and the dispatcher publishes the event for the parser to consume and acknowledge.

The upload responds `201` only after the transactional commit that stores the PDF metadata, creates the document and task rows, and inserts a `document.process` row into the PostgreSQL `outbox_events` table. A dispatcher embedded in the `api` container polls `outbox_events`, leases rows, publishes them to RabbitMQ, and marks them `published`.

RabbitMQ can be temporarily unavailable: the upload still succeeds, the outbox row stays `pending`, and the dispatcher retries with exponential backoff until the broker is reachable. Delivery is at least once, so a restart or retry can emit a duplicate `document.process` message; the parser consumes it idempotently. The shared volume makes the uploaded file available to both containers.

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
    K --> L["11. Parser extracts content<br/>persists pages<br/>then ACKs idempotently"]
    I -->|crash before mark| M["Lease expires<br/>republish<br/>duplicate"]
    M --> L
```

Upload phase (synchronous, ends with `201`):

1. The client sends a multipart PDF with `X-Tenant-ID` to `POST /upload`.
2. The API validates that the tenant is active and that the file is a PDF within the size limit, stores it on the shared uploads volume, and computes its checksum.
3. The API generates `document_id` and `task_id`, and builds the `document.process` event JSON with the same IDs and `storage_path`.
4. A single PostgreSQL transaction inserts the `documents` row, the `tasks` row (`status = queued`, `queued_at = NOW()`), and the `outbox_events` row (`status = pending`, `attempts = 0`). If any insert fails, the whole transaction rolls back and the stored file is deleted.
5. The API responds `201` with `document_id`, `task_id`, and `status = queued`. RabbitMQ is not contacted at this point.

Dispatcher phase (asynchronous, inside the `api` container):

6. Every `OUTBOX_POLL_INTERVAL` (default `1s`), the dispatcher claims a batch (up to `OUTBOX_BATCH_SIZE`, default `10`) of `pending` events whose `available_at` has passed, plus `processing` events with an expired lease, using `FOR UPDATE SKIP LOCKED`. Claimed rows move to `processing` with `attempts + 1` and `locked_until = now + OUTBOX_LEASE` (default `30s`).
7. For each claimed event, the dispatcher deserializes the payload, verifies it is a `document.process` event, and publishes it to RabbitMQ with publisher confirms, reopening the connection automatically if the broker dropped it.
8. Only after the broker confirmation, the event is marked `published` with `published_at`. On any failure (invalid payload, publish error, or failed state update), the event returns to `pending` with `available_at = now + backoff` (exponential `1s, 2s, 4s…` capped at `1m`, retried indefinitely) and a bounded `last_error`.
9. The parser consumes the event and ACKs it. If the API crashes between publishing and marking, the lease expires and the event is published again; the parser consumes the duplicate idempotently via `task_id`.

## Prerequisites

For the complete acceptance flow, install:

- Docker with Compose
- Go
- Python
- pytest

Place a real small PDF named `sample.pdf` in the repository root before uploading it. An empty or placeholder file is not sufficient.

Before running either acceptance command block, configure the host shell with `TEST_DATABASE_URL` or `DATABASE_URL` pointing to a PostgreSQL database reachable from the host, for example `postgres://rag:rag@localhost:5432/rag?sslmode=disable`. The Compose environment is not inherited by host commands, and `go test ./...` uses one of these variables for the `internal/store` integration tests.

## Acceptance Flow

After starting the stack with the first command in either block, wait until the `api` service health check reports `healthy` before issuing the upload request. If detached startup has not completed when you reach the upload command, retry the upload after the `api` health check is healthy. The upload initially returns a queued task; poll the database queries after the upload until the document and task reach their final completed states.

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

4. Upload the sample PDF:

   ```text
   curl -i -X POST http://localhost:8080/upload -H "X-Tenant-ID: $tenant_id" -F "file=@sample.pdf;type=application/pdf"
   ```

5. Poll the processing results:

   ```bash
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, status, page_count, parser_version FROM documents ORDER BY created_at DESC LIMIT 1;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, page_number, left(text_content, 120), metadata FROM document_pages ORDER BY page_number;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, attempts, status, error_message FROM tasks ORDER BY created_at DESC LIMIT 1;"
   ```

   The expected final states are document `completed`, task `completed`, and one `document_pages` row per PDF page.

6. Inspect the API and parser logs:

   ```text
   docker compose -f deployments/docker/docker-compose.yml logs api parser
   ```

7. Run the Go tests:

   ```text
   go test ./...
   ```

8. Run the parser tests:

   ```text
   python -m pytest workers/parser/tests -q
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

4. Upload the sample PDF:

   ```powershell
   curl.exe -i -X POST http://localhost:8080/upload -H "X-Tenant-ID: $tenantId" -F "file=@sample.pdf;type=application/pdf"
   ```

5. Poll the processing results:

   ```powershell
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, status, page_count, parser_version FROM documents ORDER BY created_at DESC LIMIT 1;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT document_id, page_number, LEFT(text_content, 120), metadata FROM document_pages ORDER BY page_number;"
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, attempts, status, error_message FROM tasks ORDER BY created_at DESC LIMIT 1;"
   ```

   The expected final states are document `completed`, task `completed`, and one `document_pages` row per PDF page.

6. Inspect the API and parser logs:

   ```powershell
   docker compose -f deployments/docker/docker-compose.yml logs api parser
   ```

7. Run the Go tests:

   ```powershell
   go test ./...
   ```

8. Run the parser tests:

   ```powershell
   python -m pytest workers/parser/tests -q
   ```

## Expected Checks

1. Verify the upload response:

   The upload should return HTTP `201` with document and task IDs. The initial task status is `queued`; poll the document and task queries from the acceptance flow until processing completes.

2. Verify the parser accepted the event:

   The parser logs should show `completed process event task_id=... document_id=... tenant_id=...` after extraction and persistence, before the event is acknowledged.

3. Inspect the document row:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, original_filename, status FROM documents ORDER BY created_at DESC LIMIT 1;"
   ```

4. Inspect the task row:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, document_id, status FROM tasks ORDER BY created_at DESC LIMIT 1;"
   ```

   Poll until the document status is `completed`, the task status is `completed`, and `page_count` matches the number of persisted page rows. A transient `queued` or `processing` status is expected while the parser is working.

5. Inspect the outbox events:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, task_id, status, attempts, available_at, locked_until, last_error FROM outbox_events ORDER BY created_at DESC LIMIT 10;"
   ```

   The outbox event should transition to `published` once the dispatcher delivers it to RabbitMQ. `outbox_events.status = published` and the processing statuses are independent states: `published` means the event left the outbox, while `completed` means extraction and persistence finished.

6. Verify the shared file and rows:

   The uploaded file must exist under `/var/lib/rag/uploads` in both the `api` and `parser` containers. Exactly one document row and one task row should exist for this upload, the document and task must be `completed`, and there must be one page row per PDF page. If the API was restarted during the flow, the dispatcher may have published a duplicate `document.process` message; the parser consumes duplicates idempotently without inserting another page set.

## Cleanup

```text
docker compose -f deployments/docker/docker-compose.yml down -v
```
