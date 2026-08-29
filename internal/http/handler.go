package http

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"

	"ragorchestrator/internal/document"

	"github.com/google/uuid"
)

type Repository interface {
	Ping(context.Context) error
}

type Publisher interface {
	Ping(context.Context) error
}

const (
	maxUploadBytes    int64 = 25 * 1024 * 1024 // 25 MB
	multipartOverhead int64 = 1 * 1024 * 1024 // 1 MB
	multipartMemory         = 1 * 1024 * 1024
)

type uploadResponse struct {
	DocumentID string `json:"document_id"`
	TaskID     string `json:"task_id"`
	Status     string `json:"status"`
}

// NewHandler creates a new HTTP handler with the given service, repository, and publisher.
func NewHandler(service *document.Service, repo Repository, publisher Publisher) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /upload", func(w http.ResponseWriter, r *http.Request) {
		handleUpload(w, r, service)
	})
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		if err := repo.Ping(r.Context()); err != nil {
			writeJSONError(w, http.StatusServiceUnavailable, "not_ready")
			return
		}
		if err := publisher.Ping(r.Context()); err != nil {
			writeJSONError(w, http.StatusServiceUnavailable, "not_ready")
			return
		}
		writeJSON(w, http.StatusOK, map[string]string{"status": "ready"})
	})
	return mux
}

// handleUpload handles the file upload request.
func handleUpload(w http.ResponseWriter, r *http.Request, service *document.Service) {
	tenantText := r.Header.Get("X-Tenant-ID")
	if tenantText == "" {
		writeJSONError(w, http.StatusBadRequest, "bad_request")
		return
	}
	tenantID, err := uuid.Parse(strings.TrimSpace(tenantText))
	if err != nil {
		writeJSONError(w, http.StatusBadRequest, "bad_request")
		return
	}

	r.Body = http.MaxBytesReader(w, r.Body, maxUploadBytes+multipartOverhead)
	parseErr := r.ParseMultipartForm(multipartMemory)
	if r.MultipartForm != nil {
		defer r.MultipartForm.RemoveAll()
	}
	if parseErr != nil {
		var maxBytesErr *http.MaxBytesError
		if errors.As(parseErr, &maxBytesErr) {
			writeJSONError(w, http.StatusRequestEntityTooLarge, "size_exceeded")
			return
		}
		writeJSONError(w, http.StatusBadRequest, "bad_request")
		return
	}

	file, header, err := r.FormFile("file")
	if err != nil {
		writeJSONError(w, http.StatusBadRequest, "bad_request")
		return
	}
	defer file.Close()

	result, err := service.Upload(r.Context(), tenantID, file, header.Filename, header.Header.Get("Content-Type"))
	if err != nil {
		status, message := uploadErrorResponse(err)
		writeJSONError(w, status, message)
		return
	}

	writeJSON(w, http.StatusCreated, uploadResponse{
		DocumentID: result.DocumentID.String(),
		TaskID:     result.TaskID.String(),
		Status:     result.Status,
	})
}

func uploadErrorResponse(err error) (int, string) {
	switch {
	case errors.Is(err, document.ErrInvalidPDF):
		return http.StatusBadRequest, "invalid_pdf"
	case errors.Is(err, document.ErrSizeExceeded):
		return http.StatusRequestEntityTooLarge, "size_exceeded"
	case errors.Is(err, document.ErrInactiveTenant):
		return http.StatusNotFound, "tenant_inactive"
	default:
		return http.StatusServiceUnavailable, "service_unavailable"
	}
}

// writeJSONError writes a JSON error response with the given status code and message.
func writeJSONError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"error": message})
}

// writeJSON writes a JSON response with the given status code and value.
func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}
