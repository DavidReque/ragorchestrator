package answer

import (
	"errors"
	"net/http"
	"strings"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
	"ragorchestrator/internal/query"
)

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
		httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	var request query.Request
	if !httpjson.DecodeStrict(w, r, httpjson.DefaultMaxBodyBytes, &request) {
		return
	}

	q := strings.TrimSpace(request.Query)
	if q == "" {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}
	limit := 5
	if request.Limit != nil {
		limit = *request.Limit
		if limit < 1 || limit > 10 {
			httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
			return
		}
	}
	documentIDs, ok := query.ParseDocumentIDs(request.DocumentIDs)
	if !ok {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}
	minScore, ok := query.ValidateMinScore(request.MinScore)
	if !ok {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}
	mode, ok := query.ParseMode(request.Mode)
	if !ok {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}
	rerank := query.ParseRerank(request.Rerank)

	result, err := answerer.Answer(r.Context(), tenantID, q, limit, documentIDs, minScore, mode, rerank)
	if err != nil {
		switch {
		case errors.Is(err, ErrInvalidQuery):
			httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		case errors.Is(err, ErrInactiveTenant):
			httpjson.WriteError(w, http.StatusNotFound, "tenant_inactive")
		default:
			httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		}
		return
	}
	if result.Citations == nil {
		result.Citations = []Citation{}
	}
	httpjson.Write(w, http.StatusOK, result)
}
