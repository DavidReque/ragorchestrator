package answer

import (
	"encoding/json"
	"errors"
	"io"
	"math"
	"net/http"
	"strings"

	"github.com/google/uuid"

	"ragorchestrator/internal/auth"
)

const (
	maxRequestBodyBytes = 16 * 1024
	maxDocumentIDs      = 50
)

type handlerRequest struct {
	Query       string    `json:"query"`
	Limit       *int      `json:"limit"`
	DocumentIDs *[]string `json:"document_ids"`
	MinScore    *float64  `json:"min_score"`
}

func NewHandler(answerer Answerer) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /answer", func(w http.ResponseWriter, r *http.Request) {
		handleAnswer(w, r, answerer)
	})
	return mux
}

func handleAnswer(w http.ResponseWriter, r *http.Request, answerer Answerer) {
	tenantID, ok := auth.TenantIDFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	r.Body = http.MaxBytesReader(w, r.Body, maxRequestBodyBytes)
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	var request handlerRequest
	if err := decoder.Decode(&request); err != nil {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}

	query := strings.TrimSpace(request.Query)
	if query == "" {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}
	limit := 5
	if request.Limit != nil {
		limit = *request.Limit
		if limit < 1 || limit > 10 {
			writeError(w, http.StatusBadRequest, "bad_request")
			return
		}
	}
	documentIDs, ok := parseDocumentIDs(request.DocumentIDs)
	if !ok {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}
	minScore, ok := validateMinScore(request.MinScore)
	if !ok {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}

	result, err := answerer.Answer(r.Context(), tenantID, query, limit, documentIDs, minScore)
	if err != nil {
		switch {
		case errors.Is(err, ErrInvalidQuery):
			writeError(w, http.StatusBadRequest, "bad_request")
		case errors.Is(err, ErrInactiveTenant):
			writeError(w, http.StatusNotFound, "tenant_inactive")
		default:
			writeError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}
	if result.Citations == nil {
		result.Citations = []Citation{}
	}
	writeJSON(w, http.StatusOK, result)
}

func parseDocumentIDs(raw *[]string) ([]uuid.UUID, bool) {
	if raw == nil || *raw == nil {
		return nil, true
	}
	list := *raw
	if len(list) < 1 || len(list) > maxDocumentIDs {
		return nil, false
	}
	seen := make(map[uuid.UUID]struct{}, len(list))
	deduped := make([]uuid.UUID, 0, len(list))
	for _, item := range list {
		parsed, err := uuid.Parse(strings.TrimSpace(item))
		if err != nil {
			return nil, false
		}
		if _, exists := seen[parsed]; !exists {
			seen[parsed] = struct{}{}
			deduped = append(deduped, parsed)
		}
	}
	return deduped, true
}

func validateMinScore(raw *float64) (*float64, bool) {
	if raw == nil {
		return nil, true
	}
	if math.IsNaN(*raw) || math.IsInf(*raw, 0) || *raw < 0 || *raw > 1 {
		return nil, false
	}
	return raw, true
}

func writeError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"error": message})
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}
