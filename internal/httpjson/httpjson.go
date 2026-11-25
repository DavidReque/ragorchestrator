package httpjson

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
)

// DefaultMaxBodyBytes is the default maximum JSON request body size accepted by DecodeStrict.
const DefaultMaxBodyBytes int64 = 16 * 1024

// Write sets the JSON content type, writes the HTTP status code, and encodes value as JSON.
func Write(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

// WriteError writes a JSON error payload of the form {"error": message}.
func WriteError(w http.ResponseWriter, status int, message string) {
	Write(w, status, map[string]string{"error": message})
}

// DecodeStrict decodes a single JSON value from r.Body into target, disallowing unknown fields,
// trailing tokens, and bodies exceeding maxBytes (when maxBytes > 0). On failure it writes a
// 400 bad_request JSON error response and returns false.
func DecodeStrict(w http.ResponseWriter, r *http.Request, maxBytes int64, target any) bool {
	if maxBytes > 0 {
		r.Body = http.MaxBytesReader(w, r.Body, maxBytes)
	}
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		WriteError(w, http.StatusBadRequest, "bad_request")
		return false
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		WriteError(w, http.StatusBadRequest, "bad_request")
		return false
	}
	return true
}
