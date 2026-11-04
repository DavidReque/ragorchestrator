package auth

import (
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestGenerateAPIKeyFormatAndHash(t *testing.T) {
	rawKey, keyPrefix, keyHash, err := GenerateAPIKey()
	require.NoError(t, err)
	require.True(t, strings.HasPrefix(rawKey, "rag_"))
	require.Len(t, rawKey, 68)
	require.Equal(t, rawKey[:12], keyPrefix)
	require.Len(t, keyHash, 64)

	computedHash, err := HashAPIKey(rawKey)
	require.NoError(t, err)
	require.Equal(t, keyHash, computedHash)

	secondRawKey, _, secondHash, err := GenerateAPIKey()
	require.NoError(t, err)
	require.NotEqual(t, rawKey, secondRawKey)
	require.NotEqual(t, keyHash, secondHash)
}

func TestHashAPIKeyRejectsInvalidFormat(t *testing.T) {
	tests := []struct {
		name  string
		input string
	}{
		{name: "empty", input: ""},
		{name: "missing prefix", input: "abc_" + strings.Repeat("a", 64)},
		{name: "too short", input: "rag_" + strings.Repeat("a", 63)},
		{name: "too long", input: "rag_" + strings.Repeat("a", 65)},
		{name: "non hex characters", input: "rag_" + strings.Repeat("g", 64)},
		{name: "uppercase hex rejected", input: "rag_" + strings.Repeat("A", 64)},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			_, err := HashAPIKey(test.input)
			require.Error(t, err)
		})
	}
}
