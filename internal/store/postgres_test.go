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
	var tenantsExists, outboxExists, pagesExists, chunksExists, embeddingsExists, embeddingsIndexExists, tenantAPIKeysExists bool
	if err := testPool.QueryRow(ctx, `
		SELECT
			to_regclass('public.tenants') IS NOT NULL,
			to_regclass('public.outbox_events') IS NOT NULL,
			to_regclass('public.document_pages') IS NOT NULL,
			to_regclass('public.document_chunks') IS NOT NULL,
			to_regclass('public.document_embeddings') IS NOT NULL,
			to_regclass('public.document_embeddings_embedding_hnsw_idx') IS NOT NULL,
			to_regclass('public.tenant_api_keys') IS NOT NULL`).
		Scan(&tenantsExists, &outboxExists, &pagesExists, &chunksExists, &embeddingsExists, &embeddingsIndexExists, &tenantAPIKeysExists); err != nil {
		return err
	}

	_, filename, _, ok := runtime.Caller(0)
	if !ok {
		return fmt.Errorf("locate postgres_test.go")
	}
	migrationsDir := filepath.Join(filepath.Dir(filename), "..", "..", "db", "migrations")
	if !tenantsExists {
		migration, err := os.ReadFile(filepath.Join(migrationsDir, "000001_init.up.sql"))
		if err != nil {
			return fmt.Errorf("read initial migration: %w", err)
		}
		if _, err := testPool.Exec(ctx, string(migration)); err != nil {
			return err
		}
	}
	if !outboxExists {
		migration, err := os.ReadFile(filepath.Join(migrationsDir, "000002_outbox.up.sql"))
		if err != nil {
			return fmt.Errorf("read outbox migration: %w", err)
		}
		if _, err := testPool.Exec(ctx, string(migration)); err != nil {
			return err
		}
	}
	if !pagesExists {
		migration, err := os.ReadFile(filepath.Join(migrationsDir, "000003_document_processing.up.sql"))
		if err != nil {
			return fmt.Errorf("read document processing migration: %w", err)
		}
		if _, err := testPool.Exec(ctx, string(migration)); err != nil {
			return err
		}
	}
	if !chunksExists {
		migration, err := os.ReadFile(filepath.Join(migrationsDir, "000004_document_chunking.up.sql"))
		if err != nil {
			return fmt.Errorf("read document chunking migration: %w", err)
		}
		if _, err := testPool.Exec(ctx, string(migration)); err != nil {
			return err
		}
	}
	if !embeddingsExists {
		migration, err := os.ReadFile(filepath.Join(migrationsDir, "000005_embedding.up.sql"))
		if err != nil {
			return fmt.Errorf("read document embedding migration: %w", err)
		}
		if _, err := testPool.Exec(ctx, string(migration)); err != nil {
			return err
		}
	}
	if !embeddingsIndexExists {
		migration, err := os.ReadFile(filepath.Join(migrationsDir, "000006_search.up.sql"))
		if err != nil {
			return fmt.Errorf("read search migration: %w", err)
		}
		if _, err := testPool.Exec(ctx, string(migration)); err != nil {
			return err
		}
	}
	if !tenantAPIKeysExists {
		migration, err := os.ReadFile(filepath.Join(migrationsDir, "000007_tenant_auth.up.sql"))
		if err != nil {
			return fmt.Errorf("read tenant auth migration: %w", err)
		}
		if _, err := testPool.Exec(ctx, string(migration)); err != nil {
			return err
		}
	}
	return nil
}

func newPostgresRepository(t *testing.T) *PostgresRepository {
	t.Helper()
	repo, err := NewPostgresRepository(context.Background(), testDatabaseURL)
	require.NoError(t, err)
	t.Cleanup(repo.Close)
	return repo
}

func insertActiveTenant(t *testing.T) uuid.UUID {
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
		ID:               id,
		TenantID:         tenantID,
		OriginalFilename: "report.pdf",
		ContentType:      "application/pdf",
		StoragePath:      "/uploads/" + id.String() + ".pdf",
		SizeBytes:        12,
		ChecksumSHA256:   strings.Repeat("a", 64),
		Status:           DocumentStatusPending,
	}
}

func newQueuedTask(tenantID, documentID uuid.UUID) Task {
	return Task{
		ID:         uuid.New(),
		TenantID:   tenantID,
		DocumentID: documentID,
		TaskType:   "document.parse",
		Status:     TaskStatusQueued,
		Attempts:   0,
	}
}

func newOutboxEvent(taskID uuid.UUID) OutboxEvent {
	return OutboxEvent{
		ID:        uuid.New(),
		TaskID:    taskID,
		EventType: "document.process",
		Payload:   []byte(`{"task_id":"` + taskID.String() + `"}`),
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

func createQueuedOutboxRecords(t *testing.T, repo *PostgresRepository) (Document, Task, OutboxEvent) {
	t.Helper()
	tenantID := insertActiveTenant(t)
	document := newPendingDocument(tenantID)
	task := newQueuedTask(tenantID, document.ID)
	event := newOutboxEvent(task.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(context.Background(), document, task, event))
	return document, task, event
}

func assertOutboxStatusAndLease(t *testing.T, eventID uuid.UUID, expectedStatus string, leaseExpected bool) {
	t.Helper()
	var status string
	var leaseSet bool
	err := testPool.QueryRow(context.Background(),
		`SELECT status, locked_until IS NOT NULL FROM outbox_events WHERE id = $1`, eventID).
		Scan(&status, &leaseSet)
	require.NoError(t, err)
	require.Equal(t, expectedStatus, status)
	require.Equal(t, leaseExpected, leaseSet)
}

func TestCreateDocumentTaskAndOutboxIsAtomic(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t)
	document := newPendingDocument(tenantID)
	task := newQueuedTask(tenantID, document.ID)
	event := newOutboxEvent(task.ID)

	require.NoError(t, repo.CreateDocumentTaskAndOutbox(
		context.Background(), document, task, event,
	))
	require.True(t, repositoryHasDocument(t, document.ID))
	require.True(t, repositoryHasTask(t, task.ID))
	var status string
	require.NoError(t, testPool.QueryRow(context.Background(),
		`SELECT status FROM outbox_events WHERE id = $1`, event.ID).Scan(&status))
	require.Equal(t, "pending", status)
}

func TestCreateDocumentTaskAndOutboxRollsBackAllRows(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t)
	document := newPendingDocument(tenantID)
	task := newQueuedTask(tenantID, uuid.New())
	event := newOutboxEvent(task.ID)

	require.Error(t, repo.CreateDocumentTaskAndOutbox(
		context.Background(), document, task, event,
	))
	require.False(t, repositoryHasDocument(t, document.ID))
	require.False(t, repositoryHasTask(t, task.ID))
}

func TestCreateDocumentTaskAndOutboxAcceptsChunkEvent(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t)
	document := newPendingDocument(tenantID)
	task := newQueuedTask(tenantID, document.ID)
	event := newOutboxEvent(task.ID)
	event.EventType = "document.chunk"

	require.NoError(t, repo.CreateDocumentTaskAndOutbox(
		context.Background(), document, task, event,
	))
	var status string
	require.NoError(t, testPool.QueryRow(context.Background(),
		`SELECT status FROM outbox_events WHERE id = $1`, event.ID).Scan(&status))
	require.Equal(t, "pending", status)
}

func TestCreateDocumentTaskAndOutboxAcceptsEmbedEvent(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t)
	document := newPendingDocument(tenantID)
	task := newQueuedTask(tenantID, document.ID)
	event := newOutboxEvent(task.ID)
	event.EventType = "document.embed"

	require.NoError(t, repo.CreateDocumentTaskAndOutbox(
		context.Background(), document, task, event,
	))
	var status string
	require.NoError(t, testPool.QueryRow(context.Background(),
		`SELECT status FROM outbox_events WHERE id = $1`, event.ID).Scan(&status))
	require.Equal(t, "pending", status)
}

func TestClaimOutboxEventsSetsLeaseAndIncrementsAttempts(t *testing.T) {
	repo := newPostgresRepository(t)
	_, task, event := createQueuedOutboxRecords(t, repo)

	messages, err := repo.ClaimOutboxEvents(context.Background(), time.Now().UTC(), 30*time.Second, 1)
	require.NoError(t, err)
	require.Len(t, messages, 1)
	require.Equal(t, event.ID, messages[0].ID)
	require.Equal(t, task.ID, messages[0].TaskID)
	require.Equal(t, 1, messages[0].Attempts)
	assertOutboxStatusAndLease(t, event.ID, "processing", true)
}

func TestClaimOutboxEventsReclaimsExpiredLease(t *testing.T) {
	repo := newPostgresRepository(t)
	_, _, event := createQueuedOutboxRecords(t, repo)
	_, err := testPool.Exec(context.Background(),
		`UPDATE outbox_events SET status = 'processing', attempts = 1, locked_until = NOW() - INTERVAL '1 second' WHERE id = $1`, event.ID)
	require.NoError(t, err)

	messages, err := repo.ClaimOutboxEvents(context.Background(), time.Now().UTC(), time.Second, 1)
	require.NoError(t, err)
	require.Len(t, messages, 1)
	require.Equal(t, 2, messages[0].Attempts)
}

func TestMarkOutboxPublishedIsConditional(t *testing.T) {
	repo := newPostgresRepository(t)
	_, _, event := createQueuedOutboxRecords(t, repo)
	require.Error(t, repo.MarkOutboxPublished(context.Background(), event.ID, time.Now().UTC()))
}

func TestRescheduleOutboxEventClearsLease(t *testing.T) {
	repo := newPostgresRepository(t)
	_, _, event := createQueuedOutboxRecords(t, repo)
	_, err := repo.ClaimOutboxEvents(context.Background(), time.Now().UTC(), time.Minute, 1)
	require.NoError(t, err)

	next := time.Now().UTC().Add(time.Minute)
	require.NoError(t, repo.RescheduleOutboxEvent(context.Background(), event.ID, next, strings.Repeat("界", 2048)))
	assertOutboxStatusAndLease(t, event.ID, "pending", false)
	var lastError string
	require.NoError(t, testPool.QueryRow(context.Background(),
		`SELECT last_error FROM outbox_events WHERE id = $1`, event.ID).Scan(&lastError))
	require.Len(t, []rune(lastError), maxErrorMessageLength)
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
	tenantID := insertActiveTenant(t)

	active, err := repo.TenantIsActive(context.Background(), tenantID)
	require.NoError(t, err)
	require.True(t, active)
}

func TestCreateTenantAndDuplicateSlugConflict(t *testing.T) {
	repo := newPostgresRepository(t)
	slug := "acme-" + uuid.NewString()

	tenant, err := repo.CreateTenant(context.Background(), "Acme Corp", slug)
	require.NoError(t, err)
	t.Cleanup(func() {
		_, _ = testPool.Exec(context.Background(), `DELETE FROM tenants WHERE id = $1`, tenant.ID)
	})
	require.NotEqual(t, uuid.Nil, tenant.ID)
	require.Equal(t, "Acme Corp", tenant.Name)
	require.Equal(t, slug, tenant.Slug)
	require.True(t, tenant.IsActive)
	require.False(t, tenant.CreatedAt.IsZero())

	_, err = repo.CreateTenant(context.Background(), "Acme Duplicate", slug)
	require.ErrorIs(t, err, ErrTenantConflict)
}

func TestSetTenantActiveUpdatesStatusAndChecksExistence(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t)

	updated, err := repo.SetTenantActive(context.Background(), tenantID, false)
	require.NoError(t, err)
	require.Equal(t, tenantID, updated.ID)
	require.False(t, updated.IsActive)

	reactivated, err := repo.SetTenantActive(context.Background(), tenantID, true)
	require.NoError(t, err)
	require.Equal(t, tenantID, reactivated.ID)
	require.True(t, reactivated.IsActive)

	_, err = repo.SetTenantActive(context.Background(), uuid.New(), false)
	require.ErrorIs(t, err, ErrTenantNotFound)
}

func TestCreateAuthenticateAndRevokeTenantAPIKey(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t)
	otherTenantID := insertActiveTenant(t)
	keyHash := strings.Repeat("b", 64)
	unknownHash := strings.Repeat("c", 64)

	_, err := repo.CreateTenantAPIKey(context.Background(), uuid.New(), "default", "rag_bbbbbbbb", keyHash)
	require.ErrorIs(t, err, ErrTenantNotFound)

	apiKey, err := repo.CreateTenantAPIKey(context.Background(), tenantID, "default", "rag_bbbbbbbb", keyHash)
	require.NoError(t, err)
	require.NotEqual(t, uuid.Nil, apiKey.ID)
	require.Equal(t, tenantID, apiKey.TenantID)
	require.Equal(t, "default", apiKey.Name)
	require.Equal(t, "rag_bbbbbbbb", apiKey.KeyPrefix)
	require.Equal(t, keyHash, apiKey.KeyHash)
	require.False(t, apiKey.CreatedAt.IsZero())
	require.Nil(t, apiKey.RevokedAt)

	authenticated, err := repo.AuthenticateTenantKey(context.Background(), keyHash)
	require.NoError(t, err)
	require.Equal(t, tenantID, authenticated.ID)
	require.True(t, authenticated.IsActive)

	_, err = repo.AuthenticateTenantKey(context.Background(), unknownHash)
	require.ErrorIs(t, err, ErrInvalidAPIKey)

	_, err = repo.SetTenantActive(context.Background(), tenantID, false)
	require.NoError(t, err)
	_, err = repo.AuthenticateTenantKey(context.Background(), keyHash)
	require.ErrorIs(t, err, ErrInactiveTenant)

	_, err = repo.SetTenantActive(context.Background(), tenantID, true)
	require.NoError(t, err)

	err = repo.RevokeTenantAPIKey(context.Background(), otherTenantID, apiKey.ID)
	require.ErrorIs(t, err, ErrAPIKeyNotFound)

	authenticated, err = repo.AuthenticateTenantKey(context.Background(), keyHash)
	require.NoError(t, err)
	require.Equal(t, tenantID, authenticated.ID)

	require.NoError(t, repo.RevokeTenantAPIKey(context.Background(), tenantID, apiKey.ID))
	require.NoError(t, repo.RevokeTenantAPIKey(context.Background(), tenantID, apiKey.ID))

	_, err = repo.SetTenantActive(context.Background(), tenantID, false)
	require.NoError(t, err)
	_, err = repo.AuthenticateTenantKey(context.Background(), keyHash)
	require.ErrorIs(t, err, ErrInvalidAPIKey)
}
