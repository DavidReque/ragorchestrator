package http

import (
	stdhttp "net/http"
	"net/http/httptest"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestNewRouterDelegatesFeatureRoutes(t *testing.T) {
	var uploadCalls, documentsCalls, searchCalls, answerCalls, adminCalls, statusCalls, metricsCalls int
	upload := stdhttp.HandlerFunc(func(w stdhttp.ResponseWriter, r *stdhttp.Request) {
		uploadCalls++
		w.WriteHeader(stdhttp.StatusCreated)
	})
	documents := stdhttp.HandlerFunc(func(w stdhttp.ResponseWriter, r *stdhttp.Request) {
		documentsCalls++
		w.WriteHeader(stdhttp.StatusOK)
	})
	search := stdhttp.HandlerFunc(func(w stdhttp.ResponseWriter, r *stdhttp.Request) {
		searchCalls++
		w.WriteHeader(stdhttp.StatusOK)
	})
	answer := stdhttp.HandlerFunc(func(w stdhttp.ResponseWriter, r *stdhttp.Request) {
		answerCalls++
		w.WriteHeader(stdhttp.StatusOK)
	})
	admin := stdhttp.HandlerFunc(func(w stdhttp.ResponseWriter, r *stdhttp.Request) {
		adminCalls++
		w.WriteHeader(stdhttp.StatusCreated)
	})
	status := stdhttp.HandlerFunc(func(w stdhttp.ResponseWriter, r *stdhttp.Request) {
		statusCalls++
		w.WriteHeader(stdhttp.StatusOK)
	})
	metrics := stdhttp.HandlerFunc(func(w stdhttp.ResponseWriter, r *stdhttp.Request) {
		metricsCalls++
		w.WriteHeader(stdhttp.StatusOK)
	})
	router := NewRouter(upload, documents, search, answer, admin, status, metrics)

	tests := []struct {
		name       string
		method     string
		path       string
		wantStatus int
	}{
		{name: "upload", method: stdhttp.MethodPost, path: "/upload", wantStatus: stdhttp.StatusCreated},
		{name: "list documents", method: stdhttp.MethodGet, path: "/documents", wantStatus: stdhttp.StatusOK},
		{name: "get document", method: stdhttp.MethodGet, path: "/documents/c2c29569-3678-47c6-80dc-b84bc8bdf094", wantStatus: stdhttp.StatusOK},
		{name: "patch document", method: stdhttp.MethodPatch, path: "/documents/c2c29569-3678-47c6-80dc-b84bc8bdf094", wantStatus: stdhttp.StatusOK},
		{name: "delete document", method: stdhttp.MethodDelete, path: "/documents/c2c29569-3678-47c6-80dc-b84bc8bdf094", wantStatus: stdhttp.StatusOK},
		{name: "retry document", method: stdhttp.MethodPost, path: "/documents/c2c29569-3678-47c6-80dc-b84bc8bdf094/retry", wantStatus: stdhttp.StatusOK},
		{name: "search", method: stdhttp.MethodPost, path: "/search", wantStatus: stdhttp.StatusOK},
		{name: "answer", method: stdhttp.MethodPost, path: "/answer", wantStatus: stdhttp.StatusOK},
		{name: "admin tenants", method: stdhttp.MethodPost, path: "/admin/tenants", wantStatus: stdhttp.StatusCreated},
		{name: "health", method: stdhttp.MethodGet, path: "/healthz", wantStatus: stdhttp.StatusOK},
		{name: "readiness", method: stdhttp.MethodGet, path: "/readyz", wantStatus: stdhttp.StatusOK},
		{name: "metrics", method: stdhttp.MethodGet, path: "/metrics", wantStatus: stdhttp.StatusOK},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			request := httptest.NewRequest(test.method, test.path, nil)
			response := httptest.NewRecorder()

			router.ServeHTTP(response, request)

			require.Equal(t, test.wantStatus, response.Code)
		})
	}
	require.Equal(t, 1, uploadCalls)
	require.Equal(t, 5, documentsCalls)
	require.Equal(t, 1, searchCalls)
	require.Equal(t, 1, answerCalls)
	require.Equal(t, 1, adminCalls)
	require.Equal(t, 2, statusCalls)
	require.Equal(t, 1, metricsCalls)
}

func TestNewRouterReturnsNotFoundForUnknownRoute(t *testing.T) {
	handler := stdhttp.HandlerFunc(func(stdhttp.ResponseWriter, *stdhttp.Request) {})
	router := NewRouter(handler, handler, handler, handler, handler, handler, nil)

	for _, path := range []string{"/unknown", "/metrics"} {
		request := httptest.NewRequest(stdhttp.MethodGet, path, nil)
		response := httptest.NewRecorder()

		router.ServeHTTP(response, request)

		require.Equal(t, stdhttp.StatusNotFound, response.Code, "path=%s", path)
	}
}
