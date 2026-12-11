package answer

import (
	"errors"
	"io"
	"net/http"
	"strings"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
	"ragorchestrator/internal/metadata"
	"ragorchestrator/internal/query"
)

type answerRequest struct {
	query.Request
	Stream *bool `json:"stream"`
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
		httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
		return
	}

	var request answerRequest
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
	metadataFilter, err := metadata.ValidateFilter(request.MetadataFilter)
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}
	if request.Stream != nil && *request.Stream {
		stream, err := answerer.AnswerStream(r.Context(), tenantID, q, limit, documentIDs, minScore, mode, rerank, metadataFilter)
		if err != nil {
			writeAnswerError(w, err)
			return
		}
		defer stream.Close()

		writeSSEStream(w, stream)
		return
	}

	result, err := answerer.Answer(r.Context(), tenantID, q, limit, documentIDs, minScore, mode, rerank, metadataFilter)
	if err != nil {
		writeAnswerError(w, err)
		return
	}
	if result.Citations == nil {
		result.Citations = []Citation{}
	}
	httpjson.Write(w, http.StatusOK, result)
}

func writeAnswerError(w http.ResponseWriter, err error) {
	switch {
	case errors.Is(err, ErrInvalidQuery):
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
	case errors.Is(err, ErrInactiveTenant):
		httpjson.WriteError(w, http.StatusNotFound, "tenant_inactive")
	default:
		httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
	}
}

func writeSSEStream(w http.ResponseWriter, stream io.Reader) {
	w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
	w.Header().Set("Cache-Control", "no-cache")
	w.Header().Set("X-Accel-Buffering", "no")
	w.WriteHeader(http.StatusOK)

	// Create a response controller to flush the response buffer
	rc := http.NewResponseController(w)
	_ = rc.Flush()

	// Read from the stream and write to the response in chunks
	buf := make([]byte, 4096)
	for {
		n, readErr := stream.Read(buf)
		if n > 0 {
			if _, writeErr := w.Write(buf[:n]); writeErr != nil {
				return
			}
			_ = rc.Flush()
		}
		if readErr != nil {
			return
		}
	}
}
