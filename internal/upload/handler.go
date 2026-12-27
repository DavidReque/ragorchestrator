package upload

import (
	"errors"
	"net/http"
	"strings"

	"github.com/google/uuid"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
	"ragorchestrator/internal/metadata"
	"ragorchestrator/internal/store"
)

const (
	multipartOverhead int64 = 1 * 1024 * 1024 // 1 MB
	multipartMemory         = 1 * 1024 * 1024
)

type uploadResponse struct {
	DocumentID string `json:"document_id"`
	TaskID     string `json:"task_id"`
	Status     string `json:"status"`
}

type duplicateErrorResponse struct {
	Error      string `json:"error"`
	DocumentID string `json:"document_id,omitempty"`
}

func NewHandler(service *Service) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /upload", func(w http.ResponseWriter, r *http.Request) {
		handleUpload(w, r, service)
	})
	return mux
}

func handleUpload(w http.ResponseWriter, r *http.Request, service *Service) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	r.Body = http.MaxBytesReader(w, r.Body, service.MaxUploadBytes()+multipartOverhead)
	parseErr := r.ParseMultipartForm(multipartMemory)
	if r.MultipartForm != nil {
		defer r.MultipartForm.RemoveAll()
	}
	if parseErr != nil {
		var maxBytesErr *http.MaxBytesError
		if errors.As(parseErr, &maxBytesErr) {
			httpjson.WriteError(w, http.StatusRequestEntityTooLarge, "size_exceeded")
			return
		}
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	docMetadata, ok := parseUploadMetadata(r.MultipartForm.Value["metadata"])
	if !ok {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	file, header, err := r.FormFile("file")
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}
	defer file.Close()

	result, err := service.Upload(r.Context(), tenantID, file, header.Filename, header.Header.Get("Content-Type"), docMetadata)
	if err != nil {
		// Handle duplicate document error specifically
		if errors.Is(err, store.ErrDuplicateDocument) {
			resp := duplicateErrorResponse{Error: "duplicate_document"}
			var dupErr *store.DuplicateDocumentError
			if errors.As(err, &dupErr) && dupErr.DocumentID != uuid.Nil {
				resp.DocumentID = dupErr.DocumentID.String()
			}
			httpjson.Write(w, http.StatusConflict, resp)
			return
		}
		status, message := uploadErrorResponse(err)
		httpjson.WriteError(w, status, message)
		return
	}

	httpjson.Write(w, http.StatusCreated, uploadResponse{
		DocumentID: result.DocumentID.String(),
		TaskID:     result.TaskID.String(),
		Status:     result.Status,
	})
}

// parseUploadMetadata parses the metadata from the upload request. It expects a single JSON string in the "metadata" form field. If the field is empty or not provided, it returns an empty map. If the field contains invalid JSON or multiple values, it returns an error.
func parseUploadMetadata(values []string) (map[string]any, bool) {
	if len(values) == 0 {
		return map[string]any{}, true
	}
	if len(values) > 1 {
		return nil, false
	}
	if strings.TrimSpace(values[0]) == "" {
		return map[string]any{}, true
	}
	parsed, err := metadata.ParseJSON(values[0], true)
	if err != nil {
		return nil, false
	}
	return parsed, true
}

func uploadErrorResponse(err error) (int, string) {
	switch {
	case errors.Is(err, ErrInvalidFile):
		return http.StatusBadRequest, "invalid_file"
	case errors.Is(err, ErrUnsupportedMediaType):
		return http.StatusUnsupportedMediaType, "unsupported_media_type"
	case errors.Is(err, ErrSizeExceeded):
		return http.StatusRequestEntityTooLarge, "size_exceeded"
	case errors.Is(err, ErrInactiveTenant):
		return http.StatusNotFound, "tenant_inactive"
	default:
		return http.StatusServiceUnavailable, "service_unavailable"
	}
}
