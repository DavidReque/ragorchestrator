package httpjson

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestWriteSetsContentTypeStatusAndJSONBody(t *testing.T) {
	rec := httptest.NewRecorder()

	Write(rec, http.StatusCreated, map[string]string{"status": "ok"})

	require.Equal(t, http.StatusCreated, rec.Code)
	require.Equal(t, "application/json", rec.Header().Get("Content-Type"))

	var body map[string]string
	require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &body))
	require.Equal(t, map[string]string{"status": "ok"}, body)
}

func TestWriteErrorFormatsErrorPayload(t *testing.T) {
	rec := httptest.NewRecorder()

	WriteError(rec, http.StatusBadRequest, "bad_request")

	require.Equal(t, http.StatusBadRequest, rec.Code)
	require.Equal(t, "application/json", rec.Header().Get("Content-Type"))

	var body map[string]string
	require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &body))
	require.Equal(t, map[string]string{"error": "bad_request"}, body)
}

func TestDecodeStrictAcceptsValidSingleObject(t *testing.T) {
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodPost, "/", strings.NewReader(`{"name":"acme"}`))

	var target struct {
		Name string `json:"name"`
	}
	ok := DecodeStrict(rec, req, DefaultMaxBodyBytes, &target)

	require.True(t, ok)
	require.Equal(t, "acme", target.Name)
}

func TestDecodeStrictRejectsUnknownField(t *testing.T) {
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodPost, "/", strings.NewReader(`{"name":"acme","extra":1}`))

	var target struct {
		Name string `json:"name"`
	}
	ok := DecodeStrict(rec, req, DefaultMaxBodyBytes, &target)

	require.False(t, ok)
	require.Equal(t, http.StatusBadRequest, rec.Code)

	var body map[string]string
	require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &body))
	require.Equal(t, map[string]string{"error": "bad_request"}, body)
}

func TestDecodeStrictRejectsTrailingTokens(t *testing.T) {
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodPost, "/", strings.NewReader(`{"name":"acme"}{}`))

	var target struct {
		Name string `json:"name"`
	}
	ok := DecodeStrict(rec, req, DefaultMaxBodyBytes, &target)

	require.False(t, ok)
	require.Equal(t, http.StatusBadRequest, rec.Code)

	var body map[string]string
	require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &body))
	require.Equal(t, map[string]string{"error": "bad_request"}, body)
}

func TestDecodeStrictRejectsBodyExceedingMaxBytes(t *testing.T) {
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodPost, "/", strings.NewReader(`{"name":"a-very-long-name"}`))

	var target struct {
		Name string `json:"name"`
	}
	ok := DecodeStrict(rec, req, 16, &target)

	require.False(t, ok)
	require.Equal(t, http.StatusBadRequest, rec.Code)

	var body map[string]string
	require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &body))
	require.Equal(t, map[string]string{"error": "bad_request"}, body)
}
