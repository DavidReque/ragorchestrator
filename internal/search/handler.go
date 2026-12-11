package search

import (
	"errors"
	"net/http"
	"strings"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
	"ragorchestrator/internal/metadata"
	"ragorchestrator/internal/query"
)

type handlerResponse struct {
	Results []Result `json:"results"`
}

func NewHandler(searcher Searcher) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /search", func(w http.ResponseWriter, r *http.Request) {
		handleSearch(w, r, searcher)
	})
	return mux
}

func handleSearch(w http.ResponseWriter, r *http.Request, searcher Searcher) {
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
	limit := 10
	if request.Limit != nil {
		limit = *request.Limit
		if limit < 1 || limit > 50 {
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
	metadataFilter, err := metadata.ValidateFilter(request.MetadataFilter)
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	results, err := searcher.Search(r.Context(), tenantID, q, limit, documentIDs, minScore, mode, rerank, metadataFilter)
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
	if results == nil {
		results = []Result{}
	}
	httpjson.Write(w, http.StatusOK, handlerResponse{Results: results})
}
