# Local Development

The Makefile is the recommended entry point. Run `make help` to print the targets from the current repository.

## Commands

| Command | Purpose |
| --- | --- |
| `make test` | Run unit tests. |
| `make test-unit` | Run Go, parser, and chunker unit tests without database integration tests. |
| `make test-integration` | Run PostgreSQL-backed integration tests. Requires `TEST_DATABASE_URL` or `DATABASE_URL`. |
| `make build` | Build Go packages and the API, parser, and chunker images. |
| `make compose-config` | Validate Docker Compose without starting services. |
| `make compose-up` | Build and start the local stack in the background. |
| `make compose-down` | Stop the local stack and remove its containers. |
| `make compose-restart` | Restart the local stack. |
| `make logs SERVICE=chunker` | Follow all logs or only the selected service. |
| `make db-shell` | Open `psql` in the local PostgreSQL container. |
| `make k8s-validate` | Run Kubernetes client-side dry-run validation. |
| `make acceptance-up` | Start the stack for the documented acceptance flow. |
| `make acceptance-down` | Stop the acceptance stack and remove its volumes. |
| `make clean` | Remove Python caches and Compose volumes. This deletes local development data. |

Docker is required for `make build`, `make compose-*`, `make acceptance-*`, and `make clean`. `kubectl` is required for `make k8s-validate`.

## Compose Stack

The Compose file is `deployments/docker/docker-compose.yml`. The API and parser share the `rag-uploads` volume at `/var/lib/rag/uploads`; the chunker uses PostgreSQL and RabbitMQ only.

Start and inspect the stack:

```text
make compose-up
make logs
make logs SERVICE=parser
```

The API health check is available at `http://localhost:8080/healthz`, and readiness is available at `http://localhost:8080/readyz`.

To enable offline Tesseract OCR for scanned PDFs, start the optional `parser-ocr` profile **replacing** the base `parser` service so both consumers do not compete on `document-processing`:

```text
docker compose -f deployments/docker/docker-compose.yml --profile ocr up -d --build --scale parser=0 parser-ocr
```

Stop services without deleting volumes:

```text
make compose-down
```

Remove local database, RabbitMQ, and uploaded-file volumes:

```text
make clean
```

## Tests

Unit tests:

```text
make test-unit
```

Database-backed tests need a host-reachable PostgreSQL URL. Configure one before running:

```text
TEST_DATABASE_URL=postgres://rag:rag@localhost:5432/rag?sslmode=disable make test-integration
```

The acceptance commands and expected database states are in [Acceptance Testing](acceptance-testing.md).
