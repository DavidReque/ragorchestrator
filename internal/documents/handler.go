package documents

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"os"
	"strconv"
	"time"

	"github.com/google/uuid"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"
)

const (
	defaultListLimit  = 20
	minListLimit      = 1
	maxListLimit      = 100
	deleteFileTimeout = 5 * time.Second
)

type handler struct {
	repo        store.DocumentRepository
	fileStorage storage.Storage
}

// NewHandler returns an http.Handler for the documents API.
func NewHandler(repo store.DocumentRepository, fileStorage storage.Storage) http.Handler {
	h := &handler{repo: repo, fileStorage: fileStorage}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /documents", h.handleListDocuments)
	mux.HandleFunc("GET /documents/{document_id}", h.handleGetDocument)
	mux.HandleFunc("DELETE /documents/{document_id}", h.handleDeleteDocument)
	mux.HandleFunc("POST /documents/{document_id}/retry", h.handleRetryDocument)
	return mux
}

func (h *handler) handleListDocuments(w http.ResponseWriter, r *http.Request) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		writeJSONError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	limit, ok := parseListLimit(r)
	if !ok {
		writeJSONError(w, http.StatusBadRequest, "bad_request")
		return
	}

	summaries, err := h.repo.ListDocuments(r.Context(), tenantID, limit)
	if err != nil {
		writeJSONError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	resp := listDocumentsResponse{Documents: make([]documentSummaryResponse, 0, len(summaries))}
	for _, s := range summaries {
		resp.Documents = append(resp.Documents, documentSummaryResponse{
			ID:             s.ID.String(),
			Filename:       s.OriginalFilename,
			ContentType:    s.ContentType,
			Status:         s.Status,
			PipelineStatus: s.PipelineStatus,
			ErrorMessage:   s.ErrorMessage,
			CreatedAt:      formatTime(s.CreatedAt),
			UpdatedAt:      formatTime(s.UpdatedAt),
		})
	}

	writeJSON(w, http.StatusOK, resp)
}

func parseListLimit(r *http.Request) (int, bool) {
	query := r.URL.Query()
	for key, values := range query {
		if key != "limit" || len(values) != 1 {
			return 0, false
		}
	}

	values, ok := query["limit"]
	if !ok {
		return defaultListLimit, true
	}

	limit, err := strconv.Atoi(values[0])
	if err != nil || limit < minListLimit || limit > maxListLimit {
		return 0, false
	}
	return limit, true
}

func (h *handler) handleGetDocument(w http.ResponseWriter, r *http.Request) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		writeJSONError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	documentID, err := uuid.Parse(r.PathValue("document_id"))
	if err != nil {
		writeJSONError(w, http.StatusBadRequest, "bad_request")
		return
	}

	detail, err := h.repo.GetDocument(r.Context(), tenantID, documentID)
	if err != nil {
		switch {
		case errors.Is(err, store.ErrDocumentNotFound):
			writeJSONError(w, http.StatusNotFound, "document_not_found")
		default:
			writeJSONError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}

	writeDocumentDetail(w, http.StatusOK, detail)
}

func writeDocumentDetail(w http.ResponseWriter, status int, detail store.DocumentDetail) {
	writeJSON(w, status, documentDetailResponse{
		ID:             detail.ID.String(),
		Filename:       detail.OriginalFilename,
		ContentType:    detail.ContentType,
		SizeBytes:      detail.SizeBytes,
		ChecksumSHA256: detail.ChecksumSHA256,
		Status:         detail.Status,
		PipelineStatus: detail.PipelineStatus,
		PageCount:      detail.PageCount,
		ChunkCount:     detail.ChunkCount,
		EmbeddingCount: detail.EmbeddingCount,
		ParserVersion:  detail.ParserVersion,
		ErrorMessage:   detail.ErrorMessage,
		CreatedAt:      formatTime(detail.CreatedAt),
		UpdatedAt:      formatTime(detail.UpdatedAt),
		ProcessedAt:    formatTimePtr(detail.ProcessedAt),
		Stages: documentStagesResponse{
			Parse: taskStageToResponse(detail.Stages.Parse),
			Chunk: taskStageToResponse(detail.Stages.Chunk),
			Embed: taskStageToResponse(detail.Stages.Embed),
		},
	})
}

func taskStageToResponse(stage store.TaskStage) taskStageResponse {
	resp := taskStageResponse{
		Status:       stage.Status,
		Attempts:     stage.Attempts,
		ErrorMessage: stage.ErrorMessage,
	}
	if stage.TaskID != nil {
		s := stage.TaskID.String()
		resp.TaskID = &s
	}
	if stage.UpdatedAt != nil {
		s := formatTime(*stage.UpdatedAt)
		resp.UpdatedAt = &s
	}
	return resp
}

func (h *handler) handleDeleteDocument(w http.ResponseWriter, r *http.Request) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		writeJSONError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	documentID, err := uuid.Parse(r.PathValue("document_id"))
	if err != nil {
		writeJSONError(w, http.StatusBadRequest, "bad_request")
		return
	}

	storagePath, err := h.repo.DeleteTerminalDocument(r.Context(), tenantID, documentID)
	if err != nil {
		switch {
		case errors.Is(err, store.ErrDocumentNotFound):
			writeJSONError(w, http.StatusNotFound, "document_not_found")
		case errors.Is(err, store.ErrDocumentProcessing):
			writeJSONError(w, http.StatusConflict, "document_processing")
		default:
			writeJSONError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}

	if h.fileStorage != nil && storagePath != "" {
		cleanupCtx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), deleteFileTimeout)
		defer cancel()
		if err := h.fileStorage.Delete(cleanupCtx, storagePath); err != nil {
			if !errors.Is(err, os.ErrNotExist) {
				log.Printf("documents: failed to delete storage file %s: %v", storagePath, err)
			}
		}
	}

	w.WriteHeader(http.StatusNoContent)
}

// handleRetryDocument handles the retry of a failed document processing.
func (h *handler) handleRetryDocument(w http.ResponseWriter, r *http.Request) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		writeJSONError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	documentID, err := uuid.Parse(r.PathValue("document_id"))
	if err != nil {
		writeJSONError(w, http.StatusBadRequest, "bad_request")
		return
	}

	detail, err := h.repo.RetryFailedDocument(r.Context(), tenantID, documentID)
	if err != nil {
		switch {
		case errors.Is(err, store.ErrDocumentNotFound):
			writeJSONError(w, http.StatusNotFound, "document_not_found")
		case errors.Is(err, store.ErrDocumentProcessing):
			writeJSONError(w, http.StatusConflict, "document_processing")
		case errors.Is(err, store.ErrDocumentAlreadyReady):
			writeJSONError(w, http.StatusConflict, "document_already_ready")
		default:
			writeJSONError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}

	writeDocumentDetail(w, http.StatusOK, detail)
}

func writeJSONError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"error": message})
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}
