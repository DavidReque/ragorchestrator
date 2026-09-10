package http

import (
	stdhttp "net/http"
)

// NewRouter composes feature handlers into a single HTTP handler.
// Upload owns POST /upload; status owns GET /healthz and GET /readyz.
func NewRouter(uploadHandler stdhttp.Handler, statusHandler stdhttp.Handler) stdhttp.Handler {
	mux := stdhttp.NewServeMux()
	mux.Handle("POST /upload", uploadHandler)
	mux.Handle("GET /healthz", statusHandler)
	mux.Handle("GET /readyz", statusHandler)
	return mux
}
