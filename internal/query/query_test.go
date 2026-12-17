package query

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"math"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"

	"ragorchestrator/internal/observability"
)

func TestParseDocumentIDs(t *testing.T) {
	id1 := uuid.New()
	id2 := uuid.New()

	t.Run("nil pointer returns nil true", func(t *testing.T) {
		got, ok := ParseDocumentIDs(nil)
		require.True(t, ok)
		require.Nil(t, got)
	})

	t.Run("pointer to nil slice returns nil true", func(t *testing.T) {
		var raw []string
		got, ok := ParseDocumentIDs(&raw)
		require.True(t, ok)
		require.Nil(t, got)
	})

	t.Run("empty slice is invalid", func(t *testing.T) {
		raw := []string{}
		got, ok := ParseDocumentIDs(&raw)
		require.False(t, ok)
		require.Nil(t, got)
	})

	t.Run("more than MaxDocumentIDs is invalid", func(t *testing.T) {
		raw := make([]string, MaxDocumentIDs+1)
		for i := range raw {
			raw[i] = uuid.NewString()
		}
		got, ok := ParseDocumentIDs(&raw)
		require.False(t, ok)
		require.Nil(t, got)
	})

	t.Run("invalid UUID is rejected", func(t *testing.T) {
		raw := []string{id1.String(), "not-a-uuid"}
		got, ok := ParseDocumentIDs(&raw)
		require.False(t, ok)
		require.Nil(t, got)
	})

	t.Run("trims whitespace and deduplicates preserving order", func(t *testing.T) {
		raw := []string{"  " + id1.String() + " ", id2.String(), id1.String(), " " + id2.String()}
		got, ok := ParseDocumentIDs(&raw)
		require.True(t, ok)
		require.Equal(t, []uuid.UUID{id1, id2}, got)
	})
}

func TestValidateMinScore(t *testing.T) {
	t.Run("nil returns nil true", func(t *testing.T) {
		got, ok := ValidateMinScore(nil)
		require.True(t, ok)
		require.Nil(t, got)
	})

	for _, val := range []float64{0.0, 0.5, 1.0} {
		v := val
		got, ok := ValidateMinScore(&v)
		require.True(t, ok)
		require.NotNil(t, got)
		require.Equal(t, v, *got)
	}

	for _, val := range []float64{-0.01, 1.01, math.NaN(), math.Inf(1), math.Inf(-1)} {
		v := val
		got, ok := ValidateMinScore(&v)
		require.False(t, ok)
		require.Nil(t, got)
	}
}

func TestParseMode(t *testing.T) {
	t.Run("nil returns ModeSemantic true", func(t *testing.T) {
		got, ok := ParseMode(nil)
		require.True(t, ok)
		require.Equal(t, ModeSemantic, got)
	})

	t.Run("valid modes are accepted with exact match", func(t *testing.T) {
		for _, mode := range []string{ModeSemantic, ModeHybrid} {
			raw := mode
			got, ok := ParseMode(&raw)
			require.True(t, ok, "expected mode %q to be valid", mode)
			require.Equal(t, mode, got)
		}
	})

	t.Run("invalid modes are rejected", func(t *testing.T) {
		for _, invalid := range []string{"", "HYBRID", " hybrid ", "lexical"} {
			raw := invalid
			got, ok := ParseMode(&raw)
			require.False(t, ok, "expected mode %q to be invalid", invalid)
			require.Empty(t, got)
		}
	})
}

func TestParseRerank(t *testing.T) {
	t.Run("nil returns false", func(t *testing.T) {
		require.False(t, ParseRerank(nil))
	})

	t.Run("false returns false", func(t *testing.T) {
		raw := false
		require.False(t, ParseRerank(&raw))
	})

	t.Run("true returns true", func(t *testing.T) {
		raw := true
		require.True(t, ParseRerank(&raw))
	})
}

func TestParseHTTPURL(t *testing.T) {
	got, err := ParseHTTPURL("  http://search:8090/  ")
	require.NoError(t, err)
	require.Equal(t, "http://search:8090/", got)

	got, err = ParseHTTPURL("https://example.com:8443")
	require.NoError(t, err)
	require.Equal(t, "https://example.com:8443", got)

	for _, raw := range []string{"", "   ", "/search", "ftp://host", "http://"} {
		_, err := ParseHTTPURL(raw)
		require.Error(t, err, "expected error for %q", raw)
	}
}

func TestPostInternal(t *testing.T) {
	errInvalid := errors.New("invalid")
	errInactive := errors.New("inactive")
	errUnavailable := errors.New("unavailable")
	tenantID := uuid.New()

	t.Run("sends JSON and X-Request-ID and decodes 200 response", func(t *testing.T) {
		var gotContentType, gotRequestID string
		var gotPayload InternalRequest
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			gotContentType = r.Header.Get("Content-Type")
			gotRequestID = r.Header.Get(observability.HeaderRequestID)
			raw, err := io.ReadAll(r.Body)
			require.NoError(t, err)
			require.NoError(t, json.Unmarshal(raw, &gotPayload))
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"ok":true}`))
		}))
		defer server.Close()

		ctx := observability.WithRequestID(context.Background(), "req-123")
		var out struct {
			OK bool `json:"ok"`
		}
		err := PostInternal(
			ctx,
			&http.Client{Timeout: time.Second},
			server.URL+"/internal/search",
			InternalRequest{TenantID: tenantID, Query: "hello", Limit: 5},
			&out,
			errInvalid,
			errInactive,
			errUnavailable,
		)

		require.NoError(t, err)
		require.Equal(t, "application/json", gotContentType)
		require.Equal(t, "req-123", gotRequestID)
		require.Equal(t, InternalRequest{TenantID: tenantID, Query: "hello", Limit: 5}, gotPayload)
		require.True(t, out.OK)
	})

	t.Run("maps status codes to sentinel errors", func(t *testing.T) {
		cases := []struct {
			status  int
			wantErr error
		}{
			{status: http.StatusBadRequest, wantErr: errInvalid},
			{status: http.StatusNotFound, wantErr: errInactive},
			{status: http.StatusServiceUnavailable, wantErr: errUnavailable},
		}
		for _, tc := range cases {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				w.WriteHeader(tc.status)
			}))
			var out map[string]any
			err := PostInternal(
				context.Background(),
				&http.Client{Timeout: time.Second},
				server.URL,
				InternalRequest{TenantID: tenantID, Query: "q", Limit: 1},
				&out,
				errInvalid,
				errInactive,
				errUnavailable,
			)
			server.Close()
			require.ErrorIs(t, err, tc.wantErr)
		}
	})

	t.Run("rejects malformed JSON with errUnavailable", func(t *testing.T) {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			_, _ = w.Write([]byte(`{"ok":`))
		}))
		defer server.Close()

		var out map[string]any
		err := PostInternal(
			context.Background(),
			&http.Client{Timeout: time.Second},
			server.URL,
			InternalRequest{TenantID: tenantID, Query: "q", Limit: 1},
			&out,
			errInvalid,
			errInactive,
			errUnavailable,
		)
		require.ErrorIs(t, err, errUnavailable)
	})

	t.Run("rejects oversized response with errUnavailable", func(t *testing.T) {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			_, _ = w.Write([]byte(`{"data":"` + strings.Repeat("a", int(MaxResponseBytes)) + `"}`))
		}))
		defer server.Close()

		var out map[string]any
		err := PostInternal(
			context.Background(),
			&http.Client{Timeout: time.Second},
			server.URL,
			InternalRequest{TenantID: tenantID, Query: "q", Limit: 1},
			&out,
			errInvalid,
			errInactive,
			errUnavailable,
		)
		require.ErrorIs(t, err, errUnavailable)
	})
}

func TestParseParams(t *testing.T) {
	id1 := uuid.New()
	id2 := uuid.New()

	t.Run("applies defaults for optional fields", func(t *testing.T) {
		params, ok := ParseParams(Request{Query: "  consulta  "}, 10, 50)
		require.True(t, ok)
		require.Equal(t, Params{
			Query: "consulta",
			Limit: 10,
			Mode:  ModeSemantic,
		}, params)
	})

	t.Run("accepts explicit valid options", func(t *testing.T) {
		limit := 5
		rawIDs := []string{id1.String(), id2.String(), id1.String()}
		minScore := 0.75
		mode := ModeHybrid
		rerank := true
		filter := map[string]any{"department": "legal", "year": float64(2026)}

		params, ok := ParseParams(Request{
			Query:          "consulta",
			Limit:          &limit,
			DocumentIDs:    &rawIDs,
			MinScore:       &minScore,
			Mode:           &mode,
			Rerank:         &rerank,
			MetadataFilter: &filter,
		}, 10, 50)
		require.True(t, ok)
		require.Equal(t, Params{
			Query:          "consulta",
			Limit:          5,
			DocumentIDs:    []uuid.UUID{id1, id2},
			MinScore:       &minScore,
			Mode:           ModeHybrid,
			Rerank:         true,
			MetadataFilter: filter,
		}, params)
	})

	t.Run("rejects invalid inputs", func(t *testing.T) {
		badLimitLow := 0
		badLimitHigh := 51
		badIDs := []string{"not-a-uuid"}
		badScore := 1.5
		badMode := "bm25"
		badFilter := map[string]any{"nested": map[string]any{"a": 1}}

		cases := []struct {
			name string
			req  Request
		}{
			{name: "empty query", req: Request{Query: "   "}},
			{name: "limit below 1", req: Request{Query: "q", Limit: &badLimitLow}},
			{name: "limit above max", req: Request{Query: "q", Limit: &badLimitHigh}},
			{name: "invalid document_ids", req: Request{Query: "q", DocumentIDs: &badIDs}},
			{name: "invalid min_score", req: Request{Query: "q", MinScore: &badScore}},
			{name: "invalid mode", req: Request{Query: "q", Mode: &badMode}},
			{name: "invalid metadata_filter", req: Request{Query: "q", MetadataFilter: &badFilter}},
		}
		for _, tc := range cases {
			t.Run(tc.name, func(t *testing.T) {
				_, ok := ParseParams(tc.req, 10, 50)
				require.False(t, ok)
			})
		}
	})
}

func TestParamsToInternalRequestPreservesZeroFieldsForOmitEmpty(t *testing.T) {
	tenantID := uuid.New()
	req := Params{Query: "consulta", Limit: 5}.ToInternalRequest(tenantID, false)

	require.Equal(t, tenantID, req.TenantID)
	require.Equal(t, "consulta", req.Query)
	require.Equal(t, 5, req.Limit)
	require.Empty(t, req.Mode)
	require.False(t, req.Rerank)
	require.False(t, req.Stream)
	require.Nil(t, req.DocumentIDs)
	require.Nil(t, req.MinScore)
	require.Nil(t, req.MetadataFilter)

	encoded, err := json.Marshal(req)
	require.NoError(t, err)
	raw := string(encoded)
	require.NotContains(t, raw, `"document_ids"`)
	require.NotContains(t, raw, `"min_score"`)
	require.NotContains(t, raw, `"mode"`)
	require.NotContains(t, raw, `"rerank"`)
	require.NotContains(t, raw, `"metadata_filter"`)
	require.NotContains(t, raw, `"stream"`)
}

func TestNewHTTPClient(t *testing.T) {
	baseURL, httpClient, err := NewHTTPClient("  http://search:8090/// ", "search", 2*time.Second)
	require.NoError(t, err)
	require.Equal(t, "http://search:8090", baseURL)
	require.NotNil(t, httpClient)
	require.Equal(t, 2*time.Second, httpClient.Timeout)

	for _, invalidURL := range []string{"", "not-a-url", "ftp://search:8090", "/relative"} {
		_, _, err := NewHTTPClient(invalidURL, "answer", time.Second)
		require.Error(t, err)
		require.ErrorContains(t, err, "answer")
	}

	_, _, err = NewHTTPClient("http://search:8090", "search", 0)
	require.Error(t, err)
	require.ErrorContains(t, err, "search")
}

func TestWriteError(t *testing.T) {
	errInvalid := errors.New("invalid")
	errInactive := errors.New("inactive")
	errOther := errors.New("other")

	cases := []struct {
		name     string
		err      error
		wantCode int
		wantBody string
	}{
		{name: "invalid", err: errInvalid, wantCode: http.StatusBadRequest, wantBody: `{"error":"bad_request"}`},
		{name: "inactive", err: errInactive, wantCode: http.StatusNotFound, wantBody: `{"error":"tenant_inactive"}`},
		{name: "unavailable", err: errOther, wantCode: http.StatusServiceUnavailable, wantBody: `{"error":"service_unavailable"}`},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			rec := httptest.NewRecorder()
			WriteError(rec, tc.err, errInvalid, errInactive)
			require.Equal(t, tc.wantCode, rec.Code)
			require.JSONEq(t, tc.wantBody, rec.Body.String())
		})
	}
}
