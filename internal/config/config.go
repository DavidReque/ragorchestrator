package config

import (
	"fmt"
	"os"
	"strconv"
)

type Config struct {
	HTTPAddr         string
	DatabaseURL      string
	RabbitMQURL      string
	RabbitMQExchange string
	RabbitMQQueue    string
	RabbitMQKey      string
	UploadDir        string
	MaxUploadBytes   int64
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

	return Config{
		HTTPAddr:         httpAddr,
		DatabaseURL:      os.Getenv("DATABASE_URL"),
		RabbitMQURL:      os.Getenv("RABBITMQ_URL"),
		RabbitMQExchange: os.Getenv("RABBITMQ_EXCHANGE"),
		RabbitMQQueue:    os.Getenv("RABBITMQ_QUEUE"),
		RabbitMQKey:      rabbitMQKey,
		UploadDir:        os.Getenv("UPLOAD_DIR"),
		MaxUploadBytes:   maxUploadBytes,
	}, nil
}
