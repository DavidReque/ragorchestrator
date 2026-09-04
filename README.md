# RAG Orchestrator

RAG Orchestrator accepts PDF uploads, records documents and processing tasks in PostgreSQL, and publishes document-processing events through RabbitMQ for the parser worker.

## Local Architecture

The Docker Compose stack is intended for local development and acceptance testing:

| Service | Role | Local contract |
| --- | --- | --- |
| `postgres` | Stores tenants, documents, and tasks | PostgreSQL on port `5432` |
| `rabbitmq` | Carries document-processing events | AMQP on port `5672`; management UI at `http://localhost:15672` |
| `migrate` | Applies database migrations before the API starts | Uses the local `postgres` service |
| `api` | Exposes the upload and health endpoints | HTTP on port `8080` |
| `parser` | Consumes and acknowledges document-processing events | Shares uploads with `api` |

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
kubectl apply -f deployments/k8s/
```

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
        Event["8. document.process<br/>event"]
        Parser["9. Parser worker<br/>consume and ACK"]

        Client -->|multipart PDF + X-Tenant-ID| API
        API --> Validate
        Validate -->|store PDF| Storage
        Validate -->|create document and task| Postgres
        Validate -->|publish| Event
        Event --> RabbitMQ
        RabbitMQ -->|consume| Parser
        Storage -.->|same file path available| Parser
    end
```

Start at `START HERE`: run Docker Compose, wait for the dependencies and migrations, then send the PDF to the healthy API. The API persists the document and task, publishes the event, and the parser consumes and acknowledges it.

The API validates the request, stores the PDF, creates the document and task records, and publishes a `document.process` event. The parser consumes and acknowledges the event, while the shared volume makes the uploaded file available to both containers.

## Prerequisites

For the complete acceptance flow, install:

- Docker with Compose
- Go
- Python
- pytest

Place a real small PDF named `sample.pdf` in the repository root before uploading it. An empty or placeholder file is not sufficient.

Before running either acceptance command block, configure the host shell with `TEST_DATABASE_URL` or `DATABASE_URL` pointing to a PostgreSQL database reachable from the host, for example `postgres://rag:rag@localhost:5432/rag?sslmode=disable`. The Compose environment is not inherited by host commands, and `go test ./...` uses one of these variables for the `internal/store` integration tests.

## Acceptance Flow

After starting the stack with the first command in either block, wait until the `api` service health check reports `healthy` before issuing the upload request. If detached startup has not completed when you reach the upload command, retry the upload after the `api` health check is healthy.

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

5. Inspect the API and parser logs:

   ```text
   docker compose -f deployments/docker/docker-compose.yml logs api parser
   ```

6. Run the Go tests:

   ```text
   go test ./...
   ```

7. Run the parser tests:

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

5. Inspect the API and parser logs:

   ```powershell
   docker compose -f deployments/docker/docker-compose.yml logs api parser
   ```

6. Run the Go tests:

   ```powershell
   go test ./...
   ```

7. Run the parser tests:

   ```powershell
   python -m pytest workers/parser/tests -q
   ```

## Expected Checks

1. Verify the upload response:

   The upload should return HTTP `201`. Its response should include document and task IDs, with the task in `queued` status.

2. Verify the parser accepted the event:

   The API and parser logs should show that the parser accepted the document-processing event.

3. Inspect the document row:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, original_filename, status FROM documents ORDER BY created_at DESC LIMIT 1;"
   ```

4. Inspect the task row:

   ```text
   docker compose -f deployments/docker/docker-compose.yml exec postgres psql -U rag -d rag -c "SELECT id, document_id, status FROM tasks ORDER BY created_at DESC LIMIT 1;"
   ```

5. Verify the shared file and rows:

   The uploaded file must exist under `/var/lib/rag/uploads` in both the `api` and `parser` containers. Exactly one document row and one task row should exist for this upload, and the task must be `queued`.

## Cleanup

```text
docker compose -f deployments/docker/docker-compose.yml down -v
```
