package store

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/stretchr/testify/require"
)

var (
	testDatabaseURL string
	testPool        *pgxpool.Pool
)

func TestMain(m *testing.M) {
	testDatabaseURL = os.Getenv("TEST_DATABASE_URL")
	if testDatabaseURL == "" {
		testDatabaseURL = os.Getenv("DATABASE_URL")
	}
	if testDatabaseURL == "" {
		fmt.Fprintln(os.Stderr, "TEST_DATABASE_URL or DATABASE_URL must be set for internal/store integration tests")
		os.Exit(1)
	}

	ctx := context.Background()
	var err error
	testPool, err = pgxpool.New(ctx, testDatabaseURL)
	if err == nil {
		err = testPool.Ping(ctx)
	}
	if err == nil {
		err = ensureTestSchema(ctx)
	}
	if err != nil {
		if testPool != nil {
			testPool.Close()
		}
		fmt.Fprintf(os.Stderr, "unable to prepare PostgreSQL integration database: %v\n", err)
		os.Exit(1)
	}

	exitCode := m.Run()
	testPool.Close()
	os.Exit(exitCode)
}

func ensureTestSchema(ctx context.Context) error {
	var exists bool
	if err := testPool.QueryRow(ctx, `SELECT to_regclass('public.tenants') IS NOT NULL`).Scan(&exists); err != nil {
		return err
	}
	if exists {
		return nil
	}

	_, filename, _, ok := runtime.Caller(0)
	if !ok {
		return fmt.Errorf("locate postgres_test.go")
	}
	migrationPath := filepath.Join(filepath.Dir(filename), "..", "..", "db", "migrations", "000001_init.up.sql")
	migration, err := os.ReadFile(migrationPath)
	if err != nil {
		return fmt.Errorf("read initial migration: %w", err)
	}
	_, err = testPool.Exec(ctx, string(migration))
	return err
}

func newPostgresRepository(t *testing.T) *PostgresRepository {
	t.Helper()
	repo, err := NewPostgresRepository(context.Background(), testDatabaseURL)
	require.NoError(t, err)
	t.Cleanup(repo.Close)
	return repo
}

func insertActiveTenant(t *testing.T, _ Repository) uuid.UUID {
	t.Helper()
	id := uuid.New()
	_, err := testPool.Exec(context.Background(),
		`INSERT INTO tenants (id, name, slug, is_active) VALUES ($1, $2, $3, TRUE)`,
		id, "Integration tenant", "integration-"+id.String())
	require.NoError(t, err)
	t.Cleanup(func() {
		_, _ = testPool.Exec(context.Background(), `DELETE FROM tenants WHERE id = $1`, id)
	})
	return id
}

func insertInactiveTenant(t *testing.T) uuid.UUID {
	t.Helper()
	id := uuid.New()
	_, err := testPool.Exec(context.Background(),
		`INSERT INTO tenants (id, name, slug, is_active) VALUES ($1, $2, $3, FALSE)`,
		id, "Inactive tenant", "inactive-"+id.String())
	require.NoError(t, err)
	t.Cleanup(func() {
		_, _ = testPool.Exec(context.Background(), `DELETE FROM tenants WHERE id = $1`, id)
	})
	return id
}

func newPendingDocument(tenantID uuid.UUID) Document {
	id := uuid.New()
	return Document{
		ID:                id,
		TenantID:          tenantID,
		OriginalFilename:  "report.pdf",
		ContentType:       "application/pdf",
		StoragePath:       "/uploads/" + id.String() + ".pdf",
		SizeBytes:         12,
		ChecksumSHA256:    strings.Repeat("a", 64),
		Status:            DocumentStatusPending,
	}
}

func newPendingTask(tenantID, documentID uuid.UUID) Task {
	return Task{
		ID:         uuid.New(),
		TenantID:   tenantID,
		DocumentID: documentID,
		TaskType:   "document.parse",
		Status:     TaskStatusPending,
		Attempts:   0,
	}
}

func repositoryHasDocument(t *testing.T, id uuid.UUID) bool {
	t.Helper()
	var exists bool
	err := testPool.QueryRow(context.Background(), `SELECT EXISTS (SELECT 1 FROM documents WHERE id = $1)`, id).Scan(&exists)
	require.NoError(t, err)
	return exists
}

func repositoryHasTask(t *testing.T, id uuid.UUID) bool {
	t.Helper()
	var exists bool
	err := testPool.QueryRow(context.Background(), `SELECT EXISTS (SELECT 1 FROM tasks WHERE id = $1)`, id).Scan(&exists)
	require.NoError(t, err)
	return exists
}

func createPendingRecords(t *testing.T, repo *PostgresRepository) (Document, Task) {
	t.Helper()
	tenantID := insertActiveTenant(t, repo)
	document := newPendingDocument(tenantID)
	task := newPendingTask(tenantID, document.ID)
	require.NoError(t, repo.CreateDocumentAndTask(context.Background(), document, task))
	return document, task
}

func TestCreateDocumentAndTaskIsAtomic(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t, repo)
	document := newPendingDocument(tenantID)
	task := newPendingTask(tenantID, document.ID)

	require.NoError(t, repo.CreateDocumentAndTask(context.Background(), document, task))
	require.True(t, repositoryHasDocument(t, document.ID))
	require.True(t, repositoryHasTask(t, task.ID))
}

func TestCreateDocumentAndTaskRollsBackDocumentWhenTaskInsertFails(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t, repo)
	document := newPendingDocument(tenantID)
	task := newPendingTask(tenantID, uuid.New())

	require.Error(t, repo.CreateDocumentAndTask(context.Background(), document, task))
	require.False(t, repositoryHasDocument(t, document.ID))
	require.False(t, repositoryHasTask(t, task.ID))
}

func TestTenantIsActiveReturnsFalseForInactiveOrMissingTenant(t *testing.T) {
	repo := newPostgresRepository(t)

	active, err := repo.TenantIsActive(context.Background(), uuid.New())
	require.NoError(t, err)
	require.False(t, active)

	inactiveTenantID := insertInactiveTenant(t)
	active, err = repo.TenantIsActive(context.Background(), inactiveTenantID)
	require.NoError(t, err)
	require.False(t, active)
}

func TestTenantIsActiveReturnsTrueForActiveTenant(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t, repo)

	active, err := repo.TenantIsActive(context.Background(), tenantID)
	require.NoError(t, err)
	require.True(t, active)
}

func TestMarkQueuedUpdatesTaskStateAndTimestamps(t *testing.T) {
	repo := newPostgresRepository(t)
	_, task := createPendingRecords(t, repo)
	queuedAt := time.Date(2026, time.August, 21, 12, 30, 0, 0, time.UTC)

	require.NoError(t, repo.MarkQueued(context.Background(), task.ID, task.DocumentID, queuedAt))

	var status string
	var persistedQueuedAt time.Time
	var updatedAt time.Time
	err := testPool.QueryRow(context.Background(),
		`SELECT status, queued_at, updated_at FROM tasks WHERE id = $1`, task.ID).
		Scan(&status, &persistedQueuedAt, &updatedAt)
	require.NoError(t, err)
	require.Equal(t, TaskStatusQueued, status)
	require.True(t, queuedAt.Equal(persistedQueuedAt))
	require.False(t, updatedAt.IsZero())
}

func TestMarkFailedUpdatesBothRecordsAndBoundsMessage(t *testing.T) {
	repo := newPostgresRepository(t)
	document, task := createPendingRecords(t, repo)
	message := strings.Repeat("界", 2048)

	require.NoError(t, repo.MarkFailed(context.Background(), task.ID, document.ID, message))

	var documentStatus, documentError, taskStatus, taskError string
	err := testPool.QueryRow(context.Background(),
		`SELECT d.status, d.error_message, t.status, t.error_message
		 FROM documents d JOIN tasks t ON t.document_id = d.id
		 WHERE d.id = $1 AND t.id = $2`, document.ID, task.ID).
		Scan(&documentStatus, &documentError, &taskStatus, &taskError)
	require.NoError(t, err)
	require.Equal(t, DocumentStatusFailed, documentStatus)
	require.Equal(t, TaskStatusFailed, taskStatus)
	require.Equal(t, 1024, utf8.RuneCountInString(documentError))
	require.Equal(t, documentError, taskError)
}

func TestMarkFailedRollsBackWhenTaskDoesNotExist(t *testing.T) {
	repo := newPostgresRepository(t)
	document, _ := createPendingRecords(t, repo)

	require.Error(t, repo.MarkFailed(context.Background(), uuid.New(), document.ID, "failure"))

	var status string
	err := testPool.QueryRow(context.Background(), `SELECT status FROM documents WHERE id = $1`, document.ID).Scan(&status)
	require.NoError(t, err)
	require.Equal(t, DocumentStatusPending, status)
}
