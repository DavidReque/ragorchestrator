package answer

import (
	"io"
	"net/http"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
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

	params, ok := query.ParseParams(request.Request, 5, 10)
	if !ok {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}
	if request.Stream != nil && *request.Stream {
		stream, err := answerer.AnswerStream(r.Context(), tenantID, params)
		if err != nil {
			query.WriteError(w, err, ErrInvalidQuery, ErrInactiveTenant)
			return
		}
		defer stream.Close()

		writeSSEStream(w, stream)
		return
	}

	result, err := answerer.Answer(r.Context(), tenantID, params)
	if err != nil {
		query.WriteError(w, err, ErrInvalidQuery, ErrInactiveTenant)
		return
	}
	if result.Citations == nil {
		result.Citations = []Citation{}
	}
	httpjson.Write(w, http.StatusOK, result)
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
