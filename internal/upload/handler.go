package upload

import (
	"encoding/json"
	"errors"
	"net/http"

	"github.com/google/uuid"

	"ragorchestrator/internal/auth"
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
		writeJSONError(w, http.StatusUnauthorized, "unauthorized")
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
		// Handle duplicate document error specifically
		if errors.Is(err, store.ErrDuplicateDocument) {
			resp := duplicateErrorResponse{Error: "duplicate_document"}
			var dupErr *store.DuplicateDocumentError
			if errors.As(err, &dupErr) && dupErr.DocumentID != uuid.Nil {
				resp.DocumentID = dupErr.DocumentID.String()
			}
			writeJSON(w, http.StatusConflict, resp)
			return
		}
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
	case errors.Is(err, ErrInvalidPDF):
		return http.StatusBadRequest, "invalid_pdf"
	case errors.Is(err, ErrSizeExceeded):
		return http.StatusRequestEntityTooLarge, "size_exceeded"
	case errors.Is(err, ErrInactiveTenant):
		return http.StatusNotFound, "tenant_inactive"
	default:
		return http.StatusServiceUnavailable, "service_unavailable"
	}
}

func writeJSONError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"error": message})
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}
