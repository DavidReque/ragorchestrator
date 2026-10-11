package config

import (
	"os"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

var environmentVariables = []string{
	"HTTP_ADDR",
	"DATABASE_URL",
	"RABBITMQ_URL",
	"RABBITMQ_EXCHANGE",
	"RABBITMQ_QUEUE",
	"RABBITMQ_ROUTING_KEY",
	"RABBITMQ_CHUNK_QUEUE",
	"RABBITMQ_CHUNK_ROUTING_KEY",
	"RABBITMQ_EMBED_QUEUE",
	"RABBITMQ_EMBED_ROUTING_KEY",
	"UPLOAD_DIR",
	"MAX_UPLOAD_BYTES",
	"OUTBOX_POLL_INTERVAL",
	"OUTBOX_BATCH_SIZE",
	"OUTBOX_LEASE",
}

func clearConfigEnvironment(t *testing.T) {
	t.Helper()

	previous := make(map[string]string, len(environmentVariables))
	wasSet := make(map[string]bool, len(environmentVariables))
	for _, name := range environmentVariables {
		previous[name], wasSet[name] = os.LookupEnv(name)
		require.NoError(t, os.Unsetenv(name))
	}

	t.Cleanup(func() {
		for _, name := range environmentVariables {
			if wasSet[name] {
				_ = os.Setenv(name, previous[name])
			} else {
				_ = os.Unsetenv(name)
			}
		}
	})
}

func TestLoadUsesDefaults(t *testing.T) {
	clearConfigEnvironment(t)

	cfg, err := Load()
	require.NoError(t, err)
	require.Equal(t, ":8080", cfg.HTTPAddr)
	require.Equal(t, int64(25*1024*1024), cfg.MaxUploadBytes)
	require.Equal(t, "document.process", cfg.RabbitMQKey)
	require.Equal(t, "document-chunking", cfg.RabbitMQChunkQueue)
	require.Equal(t, "document.chunk", cfg.RabbitMQChunkKey)
	require.Equal(t, "document-embedding", cfg.RabbitMQEmbedQueue)
	require.Equal(t, "document.embed", cfg.RabbitMQEmbedKey)
	require.Equal(t, time.Second, cfg.OutboxPollInterval)
	require.Equal(t, 10, cfg.OutboxBatchSize)
	require.Equal(t, 30*time.Second, cfg.OutboxLease)
}

func TestLoadRejectsNonPositiveMaxUploadBytes(t *testing.T) {
	clearConfigEnvironment(t)
	t.Setenv("MAX_UPLOAD_BYTES", "0")

	_, err := Load()
	require.Error(t, err)
}

func TestLoadRejectsInvalidMaxUploadBytes(t *testing.T) {
	for _, value := range []string{"not-a-number", "-1"} {
		t.Run(value, func(t *testing.T) {
			clearConfigEnvironment(t)
			t.Setenv("MAX_UPLOAD_BYTES", value)

			_, err := Load()
			require.Error(t, err)
		})
	}
}

func TestLoadRejectsInvalidOutboxPollInterval(t *testing.T) {
	for _, value := range []string{"not-a-duration", "0", "-1s"} {
		t.Run(value, func(t *testing.T) {
			clearConfigEnvironment(t)
			t.Setenv("OUTBOX_POLL_INTERVAL", value)

			_, err := Load()
			require.Error(t, err)
			require.ErrorContains(t, err, "OUTBOX_POLL_INTERVAL")
		})
	}
}

func TestLoadRejectsInvalidOutboxLease(t *testing.T) {
	for _, value := range []string{"not-a-duration", "0", "-1s"} {
		t.Run(value, func(t *testing.T) {
			clearConfigEnvironment(t)
			t.Setenv("OUTBOX_LEASE", value)

			_, err := Load()
			require.Error(t, err)
			require.ErrorContains(t, err, "OUTBOX_LEASE")
		})
	}
}

func TestLoadRejectsNonPositiveOutboxBatchSize(t *testing.T) {
	for _, value := range []string{"0", "-1"} {
		t.Run(value, func(t *testing.T) {
			clearConfigEnvironment(t)
			t.Setenv("OUTBOX_BATCH_SIZE", value)

			_, err := Load()
			require.Error(t, err)
			require.ErrorContains(t, err, "OUTBOX_BATCH_SIZE")
		})
	}
}

func TestLoadUsesOverridesOutboxSettings(t *testing.T) {
	clearConfigEnvironment(t)
	t.Setenv("OUTBOX_POLL_INTERVAL", "250ms")
	t.Setenv("OUTBOX_BATCH_SIZE", "25")
	t.Setenv("OUTBOX_LEASE", "45s")

	cfg, err := Load()
	require.NoError(t, err)
	require.Equal(t, 250*time.Millisecond, cfg.OutboxPollInterval)
	require.Equal(t, 25, cfg.OutboxBatchSize)
	require.Equal(t, 45*time.Second, cfg.OutboxLease)
}

func TestLoadUsesEnvironmentOverrides(t *testing.T) {
	clearConfigEnvironment(t)
	for name, value := range map[string]string{
		"HTTP_ADDR":            "127.0.0.1:9000",
		"DATABASE_URL":         "postgres://db",
		"RABBITMQ_URL":         "amqp://broker",
		"RABBITMQ_EXCHANGE":    "documents",
		"RABBITMQ_QUEUE":       "processing",
		"RABBITMQ_ROUTING_KEY": "document.created",
		"RABBITMQ_EMBED_QUEUE":       "embedding-test",
		"RABBITMQ_EMBED_ROUTING_KEY": "document.embed.test",
		"UPLOAD_DIR":           "/tmp/uploads",
		"MAX_UPLOAD_BYTES":     "1024",
		"OUTBOX_POLL_INTERVAL": "250ms",
		"OUTBOX_BATCH_SIZE":    "25",
		"OUTBOX_LEASE":         "45s",
	} {
		t.Setenv(name, value)
	}

	cfg, err := Load()
	require.NoError(t, err)
	require.Equal(t, Config{
		HTTPAddr:           "127.0.0.1:9000",
		DatabaseURL:        "postgres://db",
		RabbitMQURL:        "amqp://broker",
		RabbitMQExchange:   "documents",
		RabbitMQQueue:      "processing",
		RabbitMQKey:        "document.created",
		RabbitMQChunkQueue: "document-chunking",
		RabbitMQChunkKey:   "document.chunk",
		RabbitMQEmbedQueue: "embedding-test",
		RabbitMQEmbedKey:   "document.embed.test",
		UploadDir:          "/tmp/uploads",
		MaxUploadBytes:     1024,
		OutboxPollInterval: 250 * time.Millisecond,
		OutboxBatchSize:    25,
		OutboxLease:        45 * time.Second,
	}, cfg)
}
