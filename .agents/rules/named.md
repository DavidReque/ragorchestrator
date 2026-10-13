# Go Naming Best Practices

## 1. Package Naming

- **All lowercase, no underscores**: `package upload`, not `package uploadService` or `package upload_service`
- **Short and meaningful**: `package http`, `package store`, `package upload`
- **Avoid plurals**: `package store` not `package stores`
- **Avoid generic names**: Avoid `package util`, `package common`, `package base`

```go
// Recommended
package upload
package store
package processing

// Not recommended
package UploadService
package upload_service
package utils
```

## 2. File Naming

- **All lowercase, underscore separated**: `upload_handler.go`, `upload_service.go`
- **Test files**: `upload_handler_test.go`
- **Platform-specific**: `upload_linux.go`, `upload_windows.go`

```
upload/
├── upload_handler.go
├── upload_service.go
├── upload_store.go
└── upload_test.go
```

## 3. Directory Naming

- **All lowercase, no underscores or hyphens**: `internal/`, `cmd/`, `db/`
- **Short and descriptive**: `upload/`, `store/`, `processing/`

```
ragorchestrator/
├── cmd/                    # Main entry point
│   └── api/
├── internal/               # Private code
│   ├── upload/
│   ├── store/
│   ├── processing/
│   ├── storage/
│   └── config/
├── db/                     # Migrations
└── docs/                   # Documentation
```

## 4. Interface Naming

- **Single-method interfaces end with "-er"**: `Reader`, `Writer`, `Pinger`
- **Verb form**: `Reader`, `Executor`, `Validator`

```go
// Recommended
type Reader interface {
    Read(p []byte) (n int, err error)
}

type UploadService interface {
    Upload(req *UploadRequest) (*Document, error)
    GetStatus(id string) (*Document, error)
}

// Not recommended
type UploadInterface interface {}
type IUploadService interface {}
```

## 5. Struct Naming

- **CamelCase**: `UploadService`, `UploadHandler`
- **Avoid redundant prefixes**: `Document` not `DocumentModel`

```go
// Recommended
type UploadService struct {}
type UploadHandler struct {}
type UploadResult struct {}

// Not recommended
type upload_service struct {}
type SUploadService struct {}
type DocumentModel struct {}
```

## 6. Method/Function Naming

- **CamelCase**
- **Start with verb**: `GetDocument`, `CreateDocument`, `DeleteDocument`
- **Boolean returns use Is/Has/Can prefix**: `IsValid`, `HasPermission`

```go
// Recommended
func (s *UploadService) Upload(req *UploadRequest) (*Document, error)
func (s *UploadService) GetDocumentByID(id string) (*Document, error)
func (s *UploadService) TenantIsActive(id string) bool

// Not recommended
func (s *UploadService) upload_document()
func (s *UploadService) get_document_by_id()
func (s *UploadService) CheckTenantActive() // Should use Is/Has
```

## 7. Constant Naming

- **CamelCase**: `const MaxUploadBytes = 3`
- **Enum constants**: `const DocumentStatusCompleted = "completed"`

```go
// Recommended
const (
    DocumentStatusCompleted = "completed"
    DocumentStatusFailed    = "failed"
    MaxUploadBytes          = 3
)

// Not recommended
const (
    DOCUMENT_STATUS_COMPLETED = "completed"  // Not all uppercase
    document_status_completed = "completed"  // Not all lowercase
)
```

## 8. Error Variable Naming

- **Start with "Err"**: `ErrInvalidPDF`, `ErrSizeExceeded`

```go
// Recommended
var (
    ErrInvalidPDF   = errors.New("invalid PDF")
    ErrSizeExceeded = errors.New("PDF exceeds maximum size")
    ErrInactiveTenant = errors.New("tenant is inactive")
)
```

## 9. Acronyms Keep Consistent Case

```go
// Recommended
type HTTPRouter struct {}
var DatabaseURL string
func SavePDF() {}
func ParseJSON() {}

// Not recommended
type HttpRouter struct {}
var DatabaseUrl string
func SavePdf() {}
```

## 10. Project Structure Naming

```
ragorchestrator/
├── cmd/                    # Main programs
│   └── api/
│       └── main.go
├── internal/               # Private code
│   ├── upload/            # Upload handling
│   ├── store/             # Data access
│   ├── processing/        # Business events
│   ├── storage/           # File storage
│   └── config/            # Configuration
├── db/                     # Migrations
├── deployments/            # Deployment manifests
├── scripts/               # Scripts
├── docs/                  # Documentation
├── go.mod
└── go.sum
```

## Summary Table

| Type           | Rule                                | Example             |
| -------------- | ----------------------------------- | ------------------- |
| Package        | All lowercase, no underscores       | `package upload`    |
| File           | All lowercase, underscore separated | `upload_service.go` |
| Directory      | All lowercase, no separators        | `internal/upload/`  |
| Struct         | CamelCase, capitalized first letter | `UploadService`     |
| Interface      | CamelCase, -er suffix               | `Reader`, `Pinger`  |
| Method         | CamelCase, verb prefix              | `GetDocumentByID`   |
| Constant       | CamelCase                           | `MaxUploadBytes`    |
| Error Variable | Err prefix                          | `ErrInvalidPDF`     |
