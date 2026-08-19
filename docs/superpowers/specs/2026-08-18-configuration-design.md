# Configuration Design

## Goal

Add a tested configuration package for the `ragorchestrator` Go module. The
package must expose `config.Load() (Config, error)` and the `Config` type.

## Module

Update `go.mod` to use:

```text
module ragorchestrator
```

## Configuration API

Create package `config` with an exported `Config` struct containing:

- `HTTPAddr string`
- `DatabaseURL string`
- `RabbitMQURL string`
- `RabbitMQExchange string`
- `RabbitMQQueue string`
- `RabbitMQKey string`
- `UploadDir string`
- `MaxUploadBytes int64`

Expose `Load() (Config, error)` to read and validate environment variables.

## Environment Mapping and Defaults

| Environment variable | Config field | Default |
| --- | --- | --- |
| `HTTP_ADDR` | `HTTPAddr` | `:8080` |
| `DATABASE_URL` | `DatabaseURL` | empty string |
| `RABBITMQ_URL` | `RabbitMQURL` | empty string |
| `RABBITMQ_EXCHANGE` | `RabbitMQExchange` | empty string |
| `RABBITMQ_QUEUE` | `RabbitMQQueue` | empty string |
| `RABBITMQ_ROUTING_KEY` | `RabbitMQKey` | `document.process` |
| `UPLOAD_DIR` | `UploadDir` | empty string |
| `MAX_UPLOAD_BYTES` | `MaxUploadBytes` | `25 * 1024 * 1024` |

An explicitly set string variable, including an empty value, is used as-is.
`MAX_UPLOAD_BYTES` must parse as a base-10 signed 64-bit integer and must be
positive. Invalid or non-positive values return an error from `Load`.

## Testing

Add tests that clear all configuration environment variables before each test
and verify:

- Defaults load without error, including `:8080`, `25*1024*1024`, and
  `document.process`.
- `MAX_UPLOAD_BYTES=0` returns an error.
- Non-numeric and negative `MAX_UPLOAD_BYTES` values return errors.
- Environment overrides populate every exposed field.

Use `github.com/stretchr/testify/require` for assertions.

## Scope

This change does not validate URLs, filesystem paths, RabbitMQ names, or
whether the upload directory exists. It only maps environment values and
validates the numeric upload limit.
