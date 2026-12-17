package store

import (
	"context"
	"errors"
	"fmt"
	"strings"

	"github.com/jackc/pgx/v5/pgxpool"
)

type PostgresRepository struct {
	pool *pgxpool.Pool
}

// Ensure PostgresRepository implements the required interfaces
var _ Repository = (*PostgresRepository)(nil)
var _ OutboxRepository = (*PostgresRepository)(nil)
var _ TenantAuthenticator = (*PostgresRepository)(nil)
var _ RateLimitCounter = (*PostgresRepository)(nil)
var _ TenantAdminRepository = (*PostgresRepository)(nil)
var _ DocumentRepository = (*PostgresRepository)(nil)

// NewPostgresRepository creates a new PostgresRepository with a connection pool to the PostgreSQL database.
func NewPostgresRepository(ctx context.Context, databaseURL string) (*PostgresRepository, error) {
	if strings.TrimSpace(databaseURL) == "" {
		return nil, errors.New("database URL is required")
	}

	pool, err := pgxpool.New(ctx, databaseURL)
	if err != nil {
		return nil, fmt.Errorf("create PostgreSQL pool: %w", err)
	}
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("ping PostgreSQL: %w", err)
	}

	return &PostgresRepository{pool: pool}, nil
}

func (r *PostgresRepository) Ping(ctx context.Context) error {
	return r.pool.Ping(ctx)
}

func (r *PostgresRepository) Close() {
	if r != nil && r.pool != nil {
		r.pool.Close()
	}
}
