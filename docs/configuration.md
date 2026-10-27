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
| `UPLOAD_DIR` | empty | Directory used for uploaded PDFs. |
| `MAX_UPLOAD_BYTES` | `26214400` | Maximum upload size, 25 MiB by default. |
| `OUTBOX_POLL_INTERVAL` | `1s` | Dispatcher polling interval. |
| `OUTBOX_BATCH_SIZE` | `10` | Maximum events claimed per poll. |
| `OUTBOX_LEASE` | `30s` | Duration of an outbox processing lease. |
| `SEARCH_SERVICE_URL` | `http://search:8090` | Base URL of the internal search service. |
| `SEARCH_SERVICE_TIMEOUT` | `15s` | Timeout for each internal search call. |

Durations must use Go duration syntax such as `1s` or `500ms`. Numeric limits and durations must be greater than zero.

## Worker Variables

The parser and chunker use the following runtime settings in the local stack:

| Variable | Local value | Worker |
| --- | --- | --- |
| `PARSER_MAX_ATTEMPTS` | `3` | Parser |
| `PARSER_VERSION` | `pymupdf-v1` | Parser |
| `CHUNK_SIZE_CHARS` | `4000` | Parser and chunker |
| `CHUNK_OVERLAP_CHARS` | `400` | Parser and chunker |
| `CHUNKER_MAX_ATTEMPTS` | `3` | Chunker |
| `CHUNKER_VERSION` | `chars-v1` | Chunker |

## Search Service Variables

The internal Python search service loads the query embedding model before serving traffic:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SEARCH_HTTP_ADDR` | `:8090` | Internal HTTP listen address. |
| `DATABASE_URL` | empty | PostgreSQL connection URL. Required at runtime. |
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Query embedding model. |
| `EMBEDDING_DIMENSIONS` | `384` | Required embedding dimension; must match `vector(384)`. |
| `EMBEDDER_VERSION` | `sentence-transformers-v1` | Embedding version expected in `document_embeddings`. |
| `SENTENCE_TRANSFORMERS_HOME` | `/opt/model-cache` | Local model cache baked into the image. |

The search service does not use RabbitMQ or `rag-uploads`. In Kubernetes, `DATABASE_URL` comes from `rag-secrets`; non-secret settings come from `rag-config`, and the API resolves the service at `http://rag-search:8090`. The service has no public ingress or host port.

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
