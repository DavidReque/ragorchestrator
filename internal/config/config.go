package config

import (
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"ragorchestrator/internal/query"
)

const (
	DefaultMaxUploadBytes int64 = 25 * 1024 * 1024
	MaxAllowedUploadBytes int64 = 25 * 1024 * 1024
)

type Config struct {
	HTTPAddr                 string
	DatabaseURL              string
	RabbitMQURL              string
	RabbitMQExchange         string
	RabbitMQQueue            string
	RabbitMQKey              string
	RabbitMQChunkQueue       string
	RabbitMQChunkKey         string
	RabbitMQEmbedQueue       string
	RabbitMQEmbedKey         string
	UploadDir                string
	MaxUploadBytes           int64
	OutboxPollInterval       time.Duration
	OutboxBatchSize          int
	OutboxLease              time.Duration
	SearchServiceURL         string
	SearchServiceTimeout     time.Duration
	AnswerServiceTimeout     time.Duration
	TaskProcessingTimeout    time.Duration
	AdminAPIKey              string
	RateLimitUploadPerMinute int
	RateLimitSearchPerMinute int
	RateLimitAnswerPerMinute int
}

func Load() (Config, error) {
	httpAddr := loadString("HTTP_ADDR", ":8080")
	rabbitMQKey := loadString("RABBITMQ_ROUTING_KEY", "document.process")
	rabbitMQChunkQueue := loadString("RABBITMQ_CHUNK_QUEUE", "document-chunking")
	rabbitMQChunkKey := loadString("RABBITMQ_CHUNK_ROUTING_KEY", "document.chunk")
	rabbitMQEmbedQueue := loadString("RABBITMQ_EMBED_QUEUE", "document-embedding")
	rabbitMQEmbedKey := loadString("RABBITMQ_EMBED_ROUTING_KEY", "document.embed")

	maxUploadBytesText, maxUploadBytesSet := os.LookupEnv("MAX_UPLOAD_BYTES")
	maxUploadBytes := DefaultMaxUploadBytes
	if maxUploadBytesSet {
		parsed, err := strconv.ParseInt(maxUploadBytesText, 10, 64)
		if err != nil {
			return Config{}, fmt.Errorf("parse MAX_UPLOAD_BYTES: %w", err)
		}
		if parsed <= 0 {
			return Config{}, fmt.Errorf("MAX_UPLOAD_BYTES must be greater than zero")
		}
		if parsed > MaxAllowedUploadBytes {
			return Config{}, fmt.Errorf("MAX_UPLOAD_BYTES must not exceed %d", MaxAllowedUploadBytes)
		}
		maxUploadBytes = parsed
	}

	outboxPollInterval, err := loadPositiveDuration("OUTBOX_POLL_INTERVAL", time.Second)
	if err != nil {
		return Config{}, err
	}

	outboxLease, err := loadPositiveDuration("OUTBOX_LEASE", 30*time.Second)
	if err != nil {
		return Config{}, err
	}

	outboxBatchSize := 10
	if text, set := os.LookupEnv("OUTBOX_BATCH_SIZE"); set {
		parsed, err := strconv.Atoi(text)
		if err != nil {
			return Config{}, fmt.Errorf("parse OUTBOX_BATCH_SIZE: %w", err)
		}
		if parsed <= 0 {
			return Config{}, fmt.Errorf("OUTBOX_BATCH_SIZE must be greater than zero")
		}
		outboxBatchSize = parsed
	}

	searchServiceURL, err := loadHTTPURL("SEARCH_SERVICE_URL", "http://search:8090")
	if err != nil {
		return Config{}, err
	}

	searchServiceTimeout, err := loadPositiveDuration("SEARCH_SERVICE_TIMEOUT", 15*time.Second)
	if err != nil {
		return Config{}, err
	}

	answerServiceTimeout, err := loadPositiveDuration("ANSWER_SERVICE_TIMEOUT", 60*time.Second)
	if err != nil {
		return Config{}, err
	}

	taskProcessingTimeout, err := loadPositiveDuration("TASK_PROCESSING_TIMEOUT", 5*time.Minute)
	if err != nil {
		return Config{}, err
	}

	rateLimitUploadPerMinute, err := loadNonNegativeInt("RATE_LIMIT_UPLOAD_PER_MINUTE", 30)
	if err != nil {
		return Config{}, err
	}

	rateLimitSearchPerMinute, err := loadNonNegativeInt("RATE_LIMIT_SEARCH_PER_MINUTE", 120)
	if err != nil {
		return Config{}, err
	}

	rateLimitAnswerPerMinute, err := loadNonNegativeInt("RATE_LIMIT_ANSWER_PER_MINUTE", 20)
	if err != nil {
		return Config{}, err
	}

	return Config{
		HTTPAddr:                 httpAddr,
		DatabaseURL:              os.Getenv("DATABASE_URL"),
		RabbitMQURL:              os.Getenv("RABBITMQ_URL"),
		RabbitMQExchange:         os.Getenv("RABBITMQ_EXCHANGE"),
		RabbitMQQueue:            os.Getenv("RABBITMQ_QUEUE"),
		RabbitMQKey:              rabbitMQKey,
		RabbitMQChunkQueue:       rabbitMQChunkQueue,
		RabbitMQChunkKey:         rabbitMQChunkKey,
		RabbitMQEmbedQueue:       rabbitMQEmbedQueue,
		RabbitMQEmbedKey:         rabbitMQEmbedKey,
		UploadDir:                os.Getenv("UPLOAD_DIR"),
		MaxUploadBytes:           maxUploadBytes,
		OutboxPollInterval:       outboxPollInterval,
		OutboxBatchSize:          outboxBatchSize,
		OutboxLease:              outboxLease,
		SearchServiceURL:         searchServiceURL,
		SearchServiceTimeout:     searchServiceTimeout,
		AnswerServiceTimeout:     answerServiceTimeout,
		TaskProcessingTimeout:    taskProcessingTimeout,
		AdminAPIKey:              strings.TrimSpace(os.Getenv("ADMIN_API_KEY")),
		RateLimitUploadPerMinute: rateLimitUploadPerMinute,
		RateLimitSearchPerMinute: rateLimitSearchPerMinute,
		RateLimitAnswerPerMinute: rateLimitAnswerPerMinute,
	}, nil
}

func loadString(name, fallback string) string {
	if value, set := os.LookupEnv(name); set {
		return value
	}
	return fallback
}

func loadHTTPURL(name, fallback string) (string, error) {
	text := loadString(name, fallback)
	parsed, err := query.ParseHTTPURL(text)
	if err != nil {
		if errors.Is(err, query.ErrInvalidHTTPURL) {
			return "", fmt.Errorf("%s must be an absolute HTTP(S) URL", name)
		}
		return "", fmt.Errorf("parse %s: %w", name, err)
	}
	return parsed, nil
}

func loadPositiveDuration(name string, fallback time.Duration) (time.Duration, error) {
	text, set := os.LookupEnv(name)
	if !set {
		return fallback, nil
	}
	parsed, err := time.ParseDuration(text)
	if err != nil {
		return 0, fmt.Errorf("parse %s: %w", name, err)
	}
	if parsed <= 0 {
		return 0, fmt.Errorf("%s must be greater than zero", name)
	}
	return parsed, nil
}

// loadNonNegativeInt loads an integer from the environment variable with the given name.
func loadNonNegativeInt(name string, fallback int) (int, error) {
	text, set := os.LookupEnv(name)
	if !set {
		return fallback, nil
	}
	parsed, err := strconv.Atoi(strings.TrimSpace(text))
	if err != nil {
		return 0, fmt.Errorf("parse %s: %w", name, err)
	}
	if parsed < 0 {
		return 0, fmt.Errorf("%s must be zero or greater", name)
	}
	return parsed, nil
}
