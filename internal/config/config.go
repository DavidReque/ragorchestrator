package config

import (
	"fmt"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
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
	httpAddr, httpAddrSet := os.LookupEnv("HTTP_ADDR")
	if !httpAddrSet {
		httpAddr = ":8080"
	}

	rabbitMQKey, rabbitMQKeySet := os.LookupEnv("RABBITMQ_ROUTING_KEY")
	if !rabbitMQKeySet {
		rabbitMQKey = "document.process"
	}

	rabbitMQChunkQueue, rabbitMQChunkQueueSet := os.LookupEnv("RABBITMQ_CHUNK_QUEUE")
	if !rabbitMQChunkQueueSet {
		rabbitMQChunkQueue = "document-chunking"
	}

	rabbitMQChunkKey, rabbitMQChunkKeySet := os.LookupEnv("RABBITMQ_CHUNK_ROUTING_KEY")
	if !rabbitMQChunkKeySet {
		rabbitMQChunkKey = "document.chunk"
	}

	rabbitMQEmbedQueue, rabbitMQEmbedQueueSet := os.LookupEnv("RABBITMQ_EMBED_QUEUE")
	if !rabbitMQEmbedQueueSet {
		rabbitMQEmbedQueue = "document-embedding"
	}

	rabbitMQEmbedKey, rabbitMQEmbedKeySet := os.LookupEnv("RABBITMQ_EMBED_ROUTING_KEY")
	if !rabbitMQEmbedKeySet {
		rabbitMQEmbedKey = "document.embed"
	}

	maxUploadBytesText, maxUploadBytesSet := os.LookupEnv("MAX_UPLOAD_BYTES")
	maxUploadBytes := int64(25 * 1024 * 1024)
	if maxUploadBytesSet {
		parsed, err := strconv.ParseInt(maxUploadBytesText, 10, 64)
		if err != nil {
			return Config{}, fmt.Errorf("parse MAX_UPLOAD_BYTES: %w", err)
		}
		if parsed <= 0 {
			return Config{}, fmt.Errorf("MAX_UPLOAD_BYTES must be greater than zero")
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

func loadHTTPURL(name, fallback string) (string, error) {
	text := fallback
	if value, set := os.LookupEnv(name); set {
		text = value
	}
	parsed, err := url.Parse(strings.TrimSpace(text))
	if err != nil {
		return "", fmt.Errorf("parse %s: %w", name, err)
	}
	if (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
		return "", fmt.Errorf("%s must be an absolute HTTP(S) URL", name)
	}
	return parsed.String(), nil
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
