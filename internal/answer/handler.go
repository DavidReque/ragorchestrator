package answer

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"

	"github.com/google/uuid"
)

const maxRequestBodyBytes = 16 * 1024

type handlerRequest struct {
	Query string `json:"query"`
	Limit *int   `json:"limit"`
}

func NewHandler(answerer Answerer) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /answer", func(w http.ResponseWriter, r *http.Request) {
		handleAnswer(w, r, answerer)
	})
	return mux
}

func handleAnswer(w http.ResponseWriter, r *http.Request, answerer Answerer) {
	tenantID, err := uuid.Parse(strings.TrimSpace(r.Header.Get("X-Tenant-ID")))
	if err != nil {
		writeError(w, http.StatusBadRequest, "bad_request")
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

	result, err := answerer.Answer(r.Context(), tenantID, query, limit)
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

func writeError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"error": message})
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}
