package metadata

import (
	"encoding/json"
	"errors"
	"io"
	"math"
	"strings"
	"unicode/utf8"
)

const (
	// MaxKeys is the maximum number of entries allowed in document metadata.
	MaxKeys = 20
	// MaxKeyBytes is the maximum byte length of a metadata key.
	MaxKeyBytes = 64
	// MaxStringRunes is the maximum Unicode code point count of a string metadata value.
	MaxStringRunes = 256
	// MaxJSONBytes is the maximum serialized UTF-8 JSON size of document metadata.
	MaxJSONBytes = 4096
)

// ErrInvalidMetadata indicates that metadata or a metadata filter violates schema or size constraints.
var ErrInvalidMetadata = errors.New("invalid metadata")

// Validate checks that raw is a flat scalar metadata map within configured limits.
// A nil input normalizes to an empty non-nil map.
func Validate(raw map[string]any) (map[string]any, error) {
	if len(raw) == 0 {
		return map[string]any{}, nil
	}
	if len(raw) > MaxKeys {
		return nil, ErrInvalidMetadata
	}

	out := make(map[string]any, len(raw))
	for k, v := range raw {
		if !isValidKey(k) || !isValidValue(v) {
			return nil, ErrInvalidMetadata
		}
		out[k] = v
	}

	encoded, err := json.Marshal(out)
	if err != nil || len(encoded) > MaxJSONBytes {
		return nil, ErrInvalidMetadata
	}
	return out, nil
}

// ValidateFilter validates an optional metadata_filter object.
// A nil pointer or pointer to a nil map disables filtering; an empty map is rejected.
func ValidateFilter(raw *map[string]any) (map[string]any, error) {
	if raw == nil || *raw == nil {
		return nil, nil
	}
	if len(*raw) == 0 {
		return nil, ErrInvalidMetadata
	}
	return Validate(*raw)
}

// ParseJSON strictly decodes a JSON object string and validates it as document metadata.
func ParseJSON(raw string, allowEmpty bool) (map[string]any, error) {
	dec := json.NewDecoder(strings.NewReader(raw))
	var decoded map[string]any
	if err := dec.Decode(&decoded); err != nil || decoded == nil {
		return nil, ErrInvalidMetadata
	}

	var trailing any
	if err := dec.Decode(&trailing); err != io.EOF {
		return nil, ErrInvalidMetadata
	}
	if !allowEmpty && len(decoded) == 0 {
		return nil, ErrInvalidMetadata
	}
	return Validate(decoded)
}

func isValidKey(key string) bool {
	if len(key) == 0 || len(key) > MaxKeyBytes {
		return false
	}
	for i := 0; i < len(key); i++ {
		c := key[i]
		isAlphaNum := (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')
		if !isAlphaNum && c != '_' && c != '.' && c != '-' {
			return false
		}
	}
	return true
}

func isValidValue(val any) bool {
	switch v := val.(type) {
	case string:
		return utf8.RuneCountInString(v) <= MaxStringRunes
	case bool:
		return true
	case float64:
		return !math.IsNaN(v) && !math.IsInf(v, 0)
	case float32:
		return !math.IsNaN(float64(v)) && !math.IsInf(float64(v), 0)
	case int, int8, int16, int32, int64, uint, uint8, uint16, uint32, uint64:
		return true
	default:
		return false
	}
}
