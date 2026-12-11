package metadata

import (
	"fmt"
	"math"
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestValidateValid(t *testing.T) {
	t.Run("nil map normalizes to non-nil empty map", func(t *testing.T) {
		got, err := Validate(nil)
		require.NoError(t, err)
		require.NotNil(t, got)
		require.Empty(t, got)
	})

	t.Run("empty map succeeds", func(t *testing.T) {
		got, err := Validate(map[string]any{})
		require.NoError(t, err)
		require.NotNil(t, got)
		require.Empty(t, got)
	})

	t.Run("flat scalar types succeed", func(t *testing.T) {
		input := map[string]any{
			"department": "legal",
			"year_2026":  2026,
			"score-v1.0": 0.95,
			"published":  true,
		}
		got, err := Validate(input)
		require.NoError(t, err)
		require.Equal(t, input, got)
	})
}

func TestValidateRejectsInvalidKeys(t *testing.T) {
	invalidKeys := []string{
		"",
		"   ",
		"a b",
		"a/b",
		"a$b",
		strings.Repeat("k", MaxKeyBytes+1),
	}

	for _, key := range invalidKeys {
		t.Run(fmt.Sprintf("key_%q", key), func(t *testing.T) {
			_, err := Validate(map[string]any{key: "ok"})
			require.ErrorIs(t, err, ErrInvalidMetadata)
		})
	}

	t.Run("max key bytes succeeds", func(t *testing.T) {
		key := strings.Repeat("k", MaxKeyBytes)
		got, err := Validate(map[string]any{key: "ok"})
		require.NoError(t, err)
		require.Equal(t, "ok", got[key])
	})
}

func TestValidateRejectsInvalidValues(t *testing.T) {
	t.Run("rejects nil, nested map, slice, NaN, Inf", func(t *testing.T) {
		cases := []map[string]any{
			{"k": nil},
			{"k": map[string]any{"nested": "v"}},
			{"k": []string{"a"}},
			{"k": []any{1, 2}},
			{"k": math.NaN()},
			{"k": math.Inf(1)},
			{"k": math.Inf(-1)},
		}
		for _, tc := range cases {
			_, err := Validate(tc)
			require.ErrorIs(t, err, ErrInvalidMetadata)
		}
	})

	t.Run("enforces MaxStringRunes using UTF-8 runes", func(t *testing.T) {
		// Multi-byte rune: 'é' is 2 bytes in UTF-8, 1 rune.
		okVal := strings.Repeat("é", MaxStringRunes)
		got, err := Validate(map[string]any{"note": okVal})
		require.NoError(t, err)
		require.Equal(t, okVal, got["note"])

		tooLong := strings.Repeat("é", MaxStringRunes+1)
		_, err = Validate(map[string]any{"note": tooLong})
		require.ErrorIs(t, err, ErrInvalidMetadata)
	})
}

func TestValidateRejectsLimits(t *testing.T) {
	t.Run("max keys is 20", func(t *testing.T) {
		valid := make(map[string]any, MaxKeys)
		for i := range MaxKeys {
			valid[fmt.Sprintf("k_%d", i)] = i
		}
		got, err := Validate(valid)
		require.NoError(t, err)
		require.Len(t, got, MaxKeys)

		valid["k_extra"] = 1
		_, err = Validate(valid)
		require.ErrorIs(t, err, ErrInvalidMetadata)
	})

	t.Run("serialized JSON over 4096 bytes fails", func(t *testing.T) {
		// 18 keys * ~235 bytes each easily exceeds MaxJSONBytes while staying under MaxKeys.
		large := make(map[string]any, 18)
		val := strings.Repeat("a", MaxStringRunes)
		for i := range 18 {
			large[fmt.Sprintf("key_%02d", i)] = val
		}
		_, err := Validate(large)
		require.ErrorIs(t, err, ErrInvalidMetadata)
	})
}

func TestValidateFilter(t *testing.T) {
	t.Run("nil pointer returns nil nil", func(t *testing.T) {
		got, err := ValidateFilter(nil)
		require.NoError(t, err)
		require.Nil(t, got)
	})

	t.Run("pointer to nil map returns nil nil", func(t *testing.T) {
		var m map[string]any
		got, err := ValidateFilter(&m)
		require.NoError(t, err)
		require.Nil(t, got)
	})

	t.Run("pointer to empty map returns ErrInvalidMetadata", func(t *testing.T) {
		m := map[string]any{}
		got, err := ValidateFilter(&m)
		require.ErrorIs(t, err, ErrInvalidMetadata)
		require.Nil(t, got)
	})

	t.Run("valid non-empty map returns validated map", func(t *testing.T) {
		m := map[string]any{"department": "engineering", "active": true}
		got, err := ValidateFilter(&m)
		require.NoError(t, err)
		require.Equal(t, m, got)
	})
}

func TestParseJSON(t *testing.T) {
	t.Run("valid JSON object", func(t *testing.T) {
		got, err := ParseJSON(`{"dept":"legal","year":2026,"active":true}`, false)
		require.NoError(t, err)
		require.Equal(t, map[string]any{
			"dept":   "legal",
			"year":   float64(2026),
			"active": true,
		}, got)
	})

	t.Run("empty object depends on allowEmpty", func(t *testing.T) {
		got, err := ParseJSON(`{}`, true)
		require.NoError(t, err)
		require.NotNil(t, got)
		require.Empty(t, got)

		_, err = ParseJSON(`{}`, false)
		require.ErrorIs(t, err, ErrInvalidMetadata)
	})

	t.Run("rejects non-object, malformed, null, and trailing tokens", func(t *testing.T) {
		invalid := []string{
			``,
			`null`,
			`[]`,
			`"str"`,
			`123`,
			`{bad`,
			`{"a":1}{"b":2}`,
			`{"a":1} trailing`,
			`{"a":null}`,
		}
		for _, raw := range invalid {
			_, err := ParseJSON(raw, true)
			require.ErrorIs(t, err, ErrInvalidMetadata, "input: %s", raw)
		}
	})
}
