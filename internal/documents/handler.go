package documents

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
	"ragorchestrator/internal/metadata"
	"ragorchestrator/internal/observability"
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
	logger      *slog.Logger
}

// NewHandler returns an http.Handler for the documents API.
func NewHandler(repo store.DocumentRepository, fileStorage storage.Storage, loggers ...*slog.Logger) http.Handler {
	var logger *slog.Logger
	for _, candidate := range loggers {
		if candidate != nil {
			logger = candidate
			break
		}
	}
	if logger == nil {
		logger = slog.New(slog.NewJSONHandler(os.Stderr, nil))
	}

	h := &handler{repo: repo, fileStorage: fileStorage, logger: logger}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /documents", h.handleListDocuments)
	mux.HandleFunc("GET /documents/{document_id}", h.handleGetDocument)
	mux.HandleFunc("PATCH /documents/{document_id}", h.handleUpdateDocumentMetadata)
	mux.HandleFunc("DELETE /documents/{document_id}", h.handleDeleteDocument)
	mux.HandleFunc("POST /documents/{document_id}/retry", h.handleRetryDocument)
	return mux
}

func (h *handler) handleListDocuments(w http.ResponseWriter, r *http.Request) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	limit, metadataFilter, ok := parseListParams(r)
	if !ok {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	summaries, err := h.repo.ListDocuments(r.Context(), tenantID, limit, metadataFilter)
	if err != nil {
		httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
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
			Metadata:       normalizeMetadata(s.Metadata),
			ErrorMessage:   s.ErrorMessage,
			CreatedAt:      formatTime(s.CreatedAt),
			UpdatedAt:      formatTime(s.UpdatedAt),
		})
	}

	httpjson.Write(w, http.StatusOK, resp)
}

func parseListParams(r *http.Request) (int, map[string]any, bool) {
	query := r.URL.Query()
	for key, values := range query {
		if (key != "limit" && key != "metadata") || len(values) != 1 {
			return 0, nil, false
		}
	}

	limit := defaultListLimit
	if values, ok := query["limit"]; ok {
		parsed, err := strconv.Atoi(values[0])
		if err != nil || parsed < minListLimit || parsed > maxListLimit {
			return 0, nil, false
		}
		limit = parsed
	}

	var metadataFilter map[string]any
	if values, ok := query["metadata"]; ok {
		parsed, err := metadata.ParseJSON(values[0], false)
		if err != nil {
			return 0, nil, false
		}
		metadataFilter = parsed
	}

	return limit, metadataFilter, true
}

func (h *handler) handleGetDocument(w http.ResponseWriter, r *http.Request) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	documentID, err := uuid.Parse(r.PathValue("document_id"))
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	detail, err := h.repo.GetDocument(r.Context(), tenantID, documentID)
	if err != nil {
		switch {
		case errors.Is(err, store.ErrDocumentNotFound):
			httpjson.WriteError(w, http.StatusNotFound, "document_not_found")
		default:
			httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}

	writeDocumentDetail(w, http.StatusOK, detail)
}

func writeDocumentDetail(w http.ResponseWriter, status int, detail store.DocumentDetail) {
	httpjson.Write(w, status, documentDetailResponse{
		ID:             detail.ID.String(),
		Filename:       detail.OriginalFilename,
		ContentType:    detail.ContentType,
		SizeBytes:      detail.SizeBytes,
		ChecksumSHA256: detail.ChecksumSHA256,
		Status:         detail.Status,
		PipelineStatus: detail.PipelineStatus,
		Metadata:       normalizeMetadata(detail.Metadata),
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
		httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	documentID, err := uuid.Parse(r.PathValue("document_id"))
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	storagePath, err := h.repo.DeleteTerminalDocument(r.Context(), tenantID, documentID)
	if err != nil {
		switch {
		case errors.Is(err, store.ErrDocumentNotFound):
			httpjson.WriteError(w, http.StatusNotFound, "document_not_found")
		case errors.Is(err, store.ErrDocumentProcessing):
			httpjson.WriteError(w, http.StatusConflict, "document_processing")
		default:
			httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}

	if h.fileStorage != nil && storagePath != "" {
		cleanupCtx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), deleteFileTimeout)
		defer cancel()
		if err := h.fileStorage.Delete(cleanupCtx, storagePath); err != nil {
			if !errors.Is(err, os.ErrNotExist) {
				h.logger.WarnContext(
					r.Context(),
					"document_file_delete_failed",
					slog.String("request_id", observability.RequestIDFromContext(r.Context())),
					slog.String("tenant_id", tenantID.String()),
					slog.String("document_id", documentID.String()),
					slog.String("error", sanitizeStorageError(err, storagePath)),
				)
			}
		}
	}

	w.WriteHeader(http.StatusNoContent)
}

// handleRetryDocument handles the retry of a failed document processing.
func (h *handler) handleRetryDocument(w http.ResponseWriter, r *http.Request) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	documentID, err := uuid.Parse(r.PathValue("document_id"))
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	detail, err := h.repo.RetryFailedDocument(r.Context(), tenantID, documentID)
	if err != nil {
		switch {
		case errors.Is(err, store.ErrDocumentNotFound):
			httpjson.WriteError(w, http.StatusNotFound, "document_not_found")
		case errors.Is(err, store.ErrDocumentProcessing):
			httpjson.WriteError(w, http.StatusConflict, "document_processing")
		case errors.Is(err, store.ErrDocumentAlreadyReady):
			httpjson.WriteError(w, http.StatusConflict, "document_already_ready")
		default:
			httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}

	writeDocumentDetail(w, http.StatusOK, detail)
}

func (h *handler) handleUpdateDocumentMetadata(w http.ResponseWriter, r *http.Request) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	documentID, err := uuid.Parse(r.PathValue("document_id"))
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	var req updateDocumentMetadataRequest
	if !httpjson.DecodeStrict(w, r, httpjson.DefaultMaxBodyBytes, &req) {
		return
	}
	if req.Metadata == nil || *req.Metadata == nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	validated, err := metadata.Validate(*req.Metadata)
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	detail, err := h.repo.UpdateDocumentMetadata(r.Context(), tenantID, documentID, validated)
	if err != nil {
		switch {
		case errors.Is(err, store.ErrDocumentNotFound):
			httpjson.WriteError(w, http.StatusNotFound, "document_not_found")
		default:
			httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}

	writeDocumentDetail(w, http.StatusOK, detail)
}

func sanitizeStorageError(err error, storagePath string) string {
	var pathErr *os.PathError
	if errors.As(err, &pathErr) && pathErr.Err != nil {
		msg := pathErr.Err.Error()
		if storagePath != "" && strings.Contains(msg, storagePath) {
			return "storage delete failed"
		}
		return msg
	}
	msg := err.Error()
	if storagePath != "" && strings.Contains(msg, storagePath) {
		return "storage delete failed"
	}
	return msg
}

func normalizeMetadata(raw map[string]any) map[string]any {
	if raw == nil {
		return map[string]any{}
	}
	return raw
}
