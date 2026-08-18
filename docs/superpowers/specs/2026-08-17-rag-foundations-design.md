# RAG Foundations Design

**Fecha:** 2026-08-17  
**Estado:** Aprobado para planificación  
**Alcance:** Fase 1 del motor RAG distribuido

## Objetivo

Construir los cimientos backend de un motor RAG orientado a documentos complejos. La primera fase debe aceptar PDFs, persistir sus metadatos, registrar el trabajo de procesamiento y publicarlo en RabbitMQ. No incluye OCR, análisis geométrico, chunking semántico, embeddings, UI ni autenticación JWT.

## Decisiones

- El orquestador y la API serán un servicio Go.
- Los workers futuros serán procesos Python independientes.
- PostgreSQL será la fuente de verdad para tenants, documentos y tareas.
- RabbitMQ será el broker inicial.
- Los PDFs se almacenarán en un filesystem local configurable, montado como volumen.
- El tenant se identifica mediante el header `X-Tenant-ID`, que contiene un UUID.
- El límite máximo de un PDF será de 25 MiB.
- El flujo de publicación inicial usará estados pendientes y publicación inmediata. Una implementación posterior podrá sustituirlo por un outbox transaccional sin cambiar el contrato del evento.

## Arquitectura del monorepo

```text
.
├── cmd/
│   └── api/
│       └── main.go
├── internal/
│   ├── config/
│   ├── document/
│   ├── http/
│   ├── queue/
│   ├── storage/
│   └── store/
├── workers/
│   └── parser/
│       ├── app/
│       ├── tests/
│       ├── Dockerfile
│       └── pyproject.toml
├── db/
│   └── migrations/
│       ├── 000001_init.up.sql
│       └── 000001_init.down.sql
├── deployments/
│   ├── docker/
│   │   └── docker-compose.yml
│   └── k8s/
│       ├── api-deployment.yaml
│       ├── api-service.yaml
│       ├── parser-deployment.yaml
│       └── config.yaml
├── docs/
│   └── superpowers/
│       └── specs/
├── go.mod
└── README.md
```

`cmd/api` solo compone dependencias y arranca el proceso. `internal/http` traduce HTTP al caso de uso. `internal/document` contiene el flujo de negocio. `internal/store`, `internal/storage` e `internal/queue` exponen interfaces pequeñas y adaptadores concretos para PostgreSQL, filesystem y RabbitMQ. El código Python se mantiene separado para que API y workers puedan escalar y desplegarse de forma independiente.

## Flujo de upload

1. El cliente envía `POST /upload` como `multipart/form-data`, con el campo `file` y el header `X-Tenant-ID`.
2. El handler valida que el tenant sea un UUID, que exista en PostgreSQL y que el campo sea un PDF de hasta 25 MiB.
3. El storage escribe el contenido mediante streaming a un archivo temporal dentro del volumen configurado. La detección inicial valida la firma `%PDF-`; no se confía solo en la extensión o el MIME enviado por el cliente.
4. Al cerrar y validar el archivo, el storage lo renombra de forma atómica a una ruta basada en UUID.
5. Una transacción PostgreSQL crea el documento y una tarea `document.parse` en estado `pending`.
6. Tras el commit, la API publica un evento durable en RabbitMQ.
7. Si RabbitMQ confirma la publicación, la tarea pasa a `queued` y el documento permanece en `pending`.
8. Si falla la publicación, la tarea y el documento se marcan `failed`, se conserva el registro para diagnóstico y se elimina el archivo cuando sea seguro hacerlo.
9. El endpoint responde con `201 Created` y los IDs del documento y de la tarea.

El `task_id` identifica la operación y permite que el consumidor Python trate mensajes repetidos de forma idempotente. La publicación y la transacción de base de datos no son atómicas en esta fase; la evolución prevista para garantizar entrega eventual es una tabla outbox y un publicador separado.

## Modelo PostgreSQL

### `tenants`

- `id UUID PRIMARY KEY DEFAULT gen_random_uuid()`.
- `name TEXT NOT NULL`.
- `slug TEXT NOT NULL UNIQUE`.
- `is_active BOOLEAN NOT NULL DEFAULT TRUE`.
- `created_at` y `updated_at` con timestamps UTC.

### `documents`

- `id UUID PRIMARY KEY DEFAULT gen_random_uuid()`.
- `tenant_id UUID NOT NULL` con referencia a `tenants`.
- `original_filename TEXT NOT NULL`.
- `content_type TEXT NOT NULL`.
- `size_bytes BIGINT NOT NULL` con un rango de 1 a 25 MiB.
- `checksum_sha256 CHAR(64)` opcional.
- `storage_path TEXT NOT NULL UNIQUE`.
- `status TEXT NOT NULL` restringido a `pending`, `processing`, `completed` y `failed`.
- `error_message TEXT` opcional.
- `created_at` y `updated_at` con timestamps UTC.

### `tasks`

- `id UUID PRIMARY KEY DEFAULT gen_random_uuid()`.
- `tenant_id UUID NOT NULL` con referencia a `tenants`.
- `document_id UUID NOT NULL` con referencia a `documents`.
- `task_type TEXT NOT NULL`, inicialmente `document.parse`.
- `status TEXT NOT NULL` restringido a `pending`, `queued`, `processing`, `completed` y `failed`.
- `attempts INTEGER NOT NULL DEFAULT 0` con valor no negativo.
- `payload JSONB NOT NULL DEFAULT '{}'`.
- `error_message TEXT` opcional.
- `created_at`, `updated_at` y `queued_at` con timestamps UTC.

Las claves foráneas eliminan en cascada los documentos y tareas de un tenant eliminado, y las tareas al eliminar un documento. Los índices cubren `tenant_id`, `status`, `document_id` y consultas de tareas pendientes. La migración inicial debe habilitar `pgcrypto` para generar UUIDs.

## Contrato HTTP

### Request

```http
POST /upload HTTP/1.1
X-Tenant-ID: 00000000-0000-0000-0000-000000000001
Content-Type: multipart/form-data; boundary=...
```

El campo multipart obligatorio es `file`. El servidor limita el body completo a 25 MiB más una pequeña tolerancia de multipart y escribe por streaming para no cargar el PDF completo en memoria.

### Success response

```json
{
  "document_id": "uuid",
  "task_id": "uuid",
  "status": "queued"
}
```

### Error responses

- `400 Bad Request`: header ausente o UUID inválido, campo multipart ausente o tipo de archivo no válido.
- `413 Request Entity Too Large`: el archivo supera 25 MiB.
- `404 Not Found`: el tenant no existe o está inactivo.
- `503 Service Unavailable`: PostgreSQL o RabbitMQ no permiten completar la operación.
- `500 Internal Server Error`: error inesperado sin exponer detalles internos.

Los errores se devolverán con JSON estable, por ejemplo `{"error":"invalid_pdf"}`. Los logs internos incluirán el motivo detallado y los identificadores disponibles.

## Contrato RabbitMQ

- Exchange durable: `rag.events`.
- Tipo: `direct`.
- Cola durable: `document-processing`.
- Routing key: `document.process`.
- Mensajes persistentes.
- Publicación con publisher confirms.

```json
{
  "event_type": "document.process",
  "version": 1,
  "task_id": "uuid",
  "document_id": "uuid",
  "tenant_id": "uuid",
  "storage_path": "/var/lib/rag/uploads/uuid.pdf"
}
```

El consumidor Python debe reconocer `version`, rechazar mensajes malformados y comprobar el estado de la tarea antes de procesarla. La gestión de reintentos y dead-letter queue queda fuera de la implementación inicial, pero los campos `attempts` y `error_message` dejan preparado el modelo.

## Configuración e infraestructura

La API leerá configuración desde variables de entorno, incluyendo `HTTP_ADDR`, `DATABASE_URL`, `RABBITMQ_URL`, `RABBITMQ_EXCHANGE`, `RABBITMQ_QUEUE`, `UPLOAD_DIR` y `MAX_UPLOAD_BYTES`. Los valores sensibles solo se proporcionarán mediante el entorno o secretos de despliegue.

Docker Compose levantará API, PostgreSQL y RabbitMQ, montará el volumen de uploads y ejecutará las migraciones como paso documentado de arranque. Los manifiestos Kubernetes mantendrán API y parser en Deployments independientes, con servicios internos para PostgreSQL y RabbitMQ en el entorno de desarrollo y referencias configurables para servicios gestionados en producción.

## Manejo de errores y estados

- El archivo temporal se elimina si la validación, persistencia o publicación falla antes de completar el flujo.
- Si falla una operación después de crear registros, se actualiza el documento y la tarea a `failed` con un mensaje sanitizado.
- La ruta nunca se construye a partir de un nombre de archivo sin sanitizar; se usa el UUID del documento.
- El cierre ordenado del servidor detiene la aceptación de requests, espera los handlers activos y cierra PostgreSQL y RabbitMQ.
- La API no ejecuta procesamiento pesado; solo coordina storage, persistencia y publicación.

## Pruebas y criterios de aceptación

La Fase 1 se considera completa cuando:

- El monorepo contiene los directorios y archivos base definidos.
- La migración crea tenants, documentos y tareas con las restricciones e índices definidos.
- `POST /upload` acepta un PDF válido, lo persiste en el volumen, crea los dos registros y publica el evento esperado.
- El endpoint rechaza tenant ausente o inválido, archivos no PDF y archivos superiores a 25 MiB.
- Los errores de PostgreSQL, filesystem y RabbitMQ producen respuestas controladas y no dejan archivos temporales abandonados.
- La API expone `/healthz` y `/readyz`.
- Los tests unitarios y de integración cubren el caso exitoso y los fallos principales.
- `go test ./...` y las pruebas Python pasan en un entorno local documentado.

## Evolución posterior

La siguiente iteración puede añadir un outbox transaccional para garantizar entrega eventual entre PostgreSQL y RabbitMQ, autenticación JWT, object storage S3-compatible, dead-letter queues, OCR, análisis de layout, chunking semántico y embeddings. Ninguno de esos componentes forma parte de esta implementación inicial.
