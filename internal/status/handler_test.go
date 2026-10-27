package status

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
)

type healthRepository struct {
	pingErr   error
	pingCalls int
}

func (r *healthRepository) Ping(context.Context) error {
	r.pingCalls++
	return r.pingErr
}

type healthPublisher struct {
	pingErr   error
	pingCalls int
}

func (p *healthPublisher) Ping(context.Context) error {
	p.pingCalls++
	return p.pingErr
}

type healthSearch struct {
	pingErr   error
	pingCalls int
}

func (s *healthSearch) Ping(context.Context) error {
	s.pingCalls++
	return s.pingErr
}

func healthyRepo() *healthRepository { return &healthRepository{} }

func healthyPublisher() *healthPublisher { return &healthPublisher{} }

func healthySearch() *healthSearch { return &healthSearch{} }

func requireJSONResponse(t *testing.T, response *httptest.ResponseRecorder) {
	t.Helper()
	require.True(t, strings.HasPrefix(response.Header().Get("Content-Type"), "application/json"))
}

func TestHealthDoesNotCheckDependencies(t *testing.T) {
	repo := healthyRepo()
	publisher := healthyPublisher()
	search := healthySearch()
	request := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	response := httptest.NewRecorder()

	NewHandler(repo, publisher, search).ServeHTTP(response, request)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"status":"ok"}`, response.Body.String())
	require.Zero(t, repo.pingCalls)
	require.Zero(t, publisher.pingCalls)
	require.Zero(t, search.pingCalls)
}

func TestReadinessRequiresAllDependencies(t *testing.T) {
	repo := healthyRepo()
	publisher := healthyPublisher()
	search := healthySearch()
	request := httptest.NewRequest(http.MethodGet, "/readyz", nil)
	response := httptest.NewRecorder()

	NewHandler(repo, publisher, search).ServeHTTP(response, request)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"status":"ready"}`, response.Body.String())
	require.Equal(t, 1, repo.pingCalls)
	require.Equal(t, 1, publisher.pingCalls)
	require.Equal(t, 1, search.pingCalls)
}

func TestReadinessReturnsNotReadyWhenDependencyFails(t *testing.T) {
	tests := []struct {
		name         string
		repoErr      error
		publisherErr error
		searchErr    error
	}{
		{name: "repository", repoErr: errors.New("database down")},
		{name: "publisher", publisherErr: errors.New("broker down")},
		{name: "search", searchErr: errors.New("search down")},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			repo := &healthRepository{pingErr: test.repoErr}
			publisher := &healthPublisher{pingErr: test.publisherErr}
			search := &healthSearch{pingErr: test.searchErr}
			request := httptest.NewRequest(http.MethodGet, "/readyz", nil)
			response := httptest.NewRecorder()

			NewHandler(repo, publisher, search).ServeHTTP(response, request)

			require.Equal(t, http.StatusServiceUnavailable, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"not_ready"}`, response.Body.String())
			require.Equal(t, 1, repo.pingCalls)
		})
	}
}
