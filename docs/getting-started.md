# Getting Started

This guide starts the local Docker Compose environment. It is intended for a first run; use [Local Development](local-development.md) for the complete command reference and [Acceptance Testing](acceptance-testing.md) for the end-to-end PDF flow.

## Prerequisites

Install:

- Docker with Compose
- Go
- Python and `pytest`
- GNU Make and a POSIX shell

On Windows, use Git Bash or WSL with Make, Bash, Python, Go, and Docker available on `PATH`.

For the acceptance flow, also place a real text-bearing PDF named `sample.pdf` in the repository root. It must contain selectable text and enough content to produce at least one chunk. A scanned-image-only PDF requires the optional `parser-ocr` profile (`OCR_ENABLED=true`); see [Local Development](local-development.md).

## Start the Stack

From the repository root:

```text
make compose-up
```

This builds and starts PostgreSQL, RabbitMQ, the migration service, the API, the parser, and the chunker in the background. Migrations run before the API and workers start.

Check the API health endpoint:

```text
curl http://localhost:8080/healthz
```

The local services are available at:

| Service | Address |
| --- | --- |
| API | `http://localhost:8080` |
| PostgreSQL | `localhost:5432` |
| RabbitMQ AMQP | `localhost:5672` |
| RabbitMQ management UI | `http://localhost:15672` |

The Compose development credentials are `rag` / `rag`. They are not production credentials.

## Run Tests

```text
make test
```

The integration tests require `TEST_DATABASE_URL` or `DATABASE_URL` pointing to a reachable PostgreSQL database. The integration target does not start PostgreSQL automatically.

## Next Steps

- Understand the services and event flow in [Architecture](architecture.md).
- Find all development commands in [Local Development](local-development.md).
- Review environment variables in [Configuration](configuration.md).
- Follow the complete upload flow in [Acceptance Testing](acceptance-testing.md).
- Deploy the manifests with [Kubernetes](kubernetes.md).
