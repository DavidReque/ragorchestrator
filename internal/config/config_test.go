package config

import (
	"os"
	"testing"

	"github.com/stretchr/testify/require"
)

var environmentVariables = []string{
	"HTTP_ADDR",
	"DATABASE_URL",
	"RABBITMQ_URL",
	"RABBITMQ_EXCHANGE",
	"RABBITMQ_QUEUE",
	"RABBITMQ_ROUTING_KEY",
	"UPLOAD_DIR",
	"MAX_UPLOAD_BYTES",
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

func TestLoadUsesEnvironmentOverrides(t *testing.T) {
	clearConfigEnvironment(t)
	for name, value := range map[string]string{
		"HTTP_ADDR":            "127.0.0.1:9000",
		"DATABASE_URL":         "postgres://db",
		"RABBITMQ_URL":         "amqp://broker",
		"RABBITMQ_EXCHANGE":    "documents",
		"RABBITMQ_QUEUE":       "processing",
		"RABBITMQ_ROUTING_KEY": "document.created",
		"UPLOAD_DIR":           "/tmp/uploads",
		"MAX_UPLOAD_BYTES":     "1024",
	} {
		t.Setenv(name, value)
	}

	cfg, err := Load()
	require.NoError(t, err)
	require.Equal(t, Config{
		HTTPAddr:         "127.0.0.1:9000",
		DatabaseURL:      "postgres://db",
		RabbitMQURL:      "amqp://broker",
		RabbitMQExchange: "documents",
		RabbitMQQueue:    "processing",
		RabbitMQKey:      "document.created",
		UploadDir:        "/tmp/uploads",
		MaxUploadBytes:   1024,
	}, cfg)
}
