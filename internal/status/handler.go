package status

import (
	"context"
	"net/http"

	"ragorchestrator/internal/httpjson"
)

// Pinger is implemented by dependencies whose readiness can be probed.
type Pinger interface {
	Ping(context.Context) error
}

// NewHandler creates a status-only HTTP handler owning liveness and readiness.
func NewHandler(repo Pinger, publisher Pinger, search Pinger) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", handleHealth)
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		handleReady(w, r, repo, publisher, search)
	})
	return mux
}

func handleHealth(w http.ResponseWriter, _ *http.Request) {
	httpjson.Write(w, http.StatusOK, map[string]string{"status": "ok"})
}

func handleReady(w http.ResponseWriter, r *http.Request, repo Pinger, publisher Pinger, search Pinger) {
	if err := repo.Ping(r.Context()); err != nil {
		httpjson.WriteError(w, http.StatusServiceUnavailable, "not_ready")
		return
	}
	if err := publisher.Ping(r.Context()); err != nil {
		httpjson.WriteError(w, http.StatusServiceUnavailable, "not_ready")
		return
	}
	if err := search.Ping(r.Context()); err != nil {
		httpjson.WriteError(w, http.StatusServiceUnavailable, "not_ready")
		return
	}
	httpjson.Write(w, http.StatusOK, map[string]string{"status": "ready"})
}
