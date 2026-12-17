package search

import (
	"net/http"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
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

	params, ok := query.ParseParams(request, 10, 50)
	if !ok {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	results, err := searcher.Search(r.Context(), tenantID, params)
	if err != nil {
		query.WriteError(w, err, ErrInvalidQuery, ErrInactiveTenant)
		return
	}
	if results == nil {
		results = []Result{}
	}
	httpjson.Write(w, http.StatusOK, handlerResponse{Results: results})
}
