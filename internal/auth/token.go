package auth

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
)

const (
	apiKeyPrefix     = "rag_"
	apiKeyRandomSize = 32
	apiKeyTotalLen   = len(apiKeyPrefix) + apiKeyRandomSize*2
	apiKeyPrefixLen  = 12
)

var ErrInvalidAPIKeyFormat = errors.New("invalid api key format")

func GenerateAPIKey() (rawKey, keyPrefix, keyHash string, err error) {
	randomBytes := make([]byte, apiKeyRandomSize)
	if _, err := rand.Read(randomBytes); err != nil {
		return "", "", "", fmt.Errorf("read random bytes for api key: %w", err)
	}
	rawKey = apiKeyPrefix + hex.EncodeToString(randomBytes)
	keyPrefix = rawKey[:apiKeyPrefixLen]
	sum := sha256.Sum256([]byte(rawKey))
	keyHash = hex.EncodeToString(sum[:])
	return rawKey, keyPrefix, keyHash, nil
}

func HashAPIKey(rawKey string) (string, error) {
	trimmed := strings.TrimSpace(rawKey)
	if len(trimmed) != apiKeyTotalLen || !strings.HasPrefix(trimmed, apiKeyPrefix) {
		return "", ErrInvalidAPIKeyFormat
	}
	hexPart := trimmed[len(apiKeyPrefix):]
	for i := 0; i < len(hexPart); i++ {
		ch := hexPart[i]
		isDigit := ch >= '0' && ch <= '9'
		isLowerHex := ch >= 'a' && ch <= 'f'
		if !isDigit && !isLowerHex {
			return "", ErrInvalidAPIKeyFormat
		}
	}
	sum := sha256.Sum256([]byte(trimmed))
	return hex.EncodeToString(sum[:]), nil
}
