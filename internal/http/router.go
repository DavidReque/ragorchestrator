package http

import (
	stdhttp "net/http"
)

// NewRouter composes feature handlers into a single HTTP handler.
// Upload owns POST /upload; documents owns /documents/*; search owns POST /search; answer owns POST /answer; admin owns /admin/*; status owns GET /healthz and GET /readyz; metrics owns GET /metrics when non-nil.
func NewRouter(uploadHandler stdhttp.Handler, documentsHandler stdhttp.Handler, searchHandler stdhttp.Handler, answerHandler stdhttp.Handler, adminHandler stdhttp.Handler, statusHandler stdhttp.Handler, metricsHandler stdhttp.Handler) stdhttp.Handler {
	mux := stdhttp.NewServeMux()
	mux.Handle("POST /upload", uploadHandler)
	mux.Handle("GET /documents", documentsHandler)
	mux.Handle("GET /documents/", documentsHandler)
	mux.Handle("PATCH /documents/", documentsHandler)
	mux.Handle("DELETE /documents/", documentsHandler)
	mux.Handle("POST /documents/", documentsHandler)
	mux.Handle("POST /search", searchHandler)
	mux.Handle("POST /answer", answerHandler)
	mux.Handle("/admin/", adminHandler)
	mux.Handle("GET /healthz", statusHandler)
	mux.Handle("GET /readyz", statusHandler)
	if metricsHandler != nil {
		// If metricsHandler is nil, we don't register the /metrics endpoint. This allows for optional metrics support.
		mux.Handle("GET /metrics", metricsHandler)
	}
	return mux
}
