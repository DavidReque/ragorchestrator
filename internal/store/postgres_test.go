package store

import (
	"context"
	"crypto/sha256"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/stretchr/testify/require"
)

var (
	testDatabaseURL string
	testPool        *pgxpool.Pool
)

func TestMain(m *testing.M) {
	baseDatabaseURL := os.Getenv("TEST_DATABASE_URL")
	if baseDatabaseURL == "" {
		baseDatabaseURL = os.Getenv("DATABASE_URL")
	}
	if baseDatabaseURL == "" {
		fmt.Fprintln(os.Stderr, "TEST_DATABASE_URL or DATABASE_URL must be set for internal/store integration tests")
		os.Exit(1)
	}

	ctx := context.Background()
	schemaName := "store_test_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	testDatabaseURL = withSearchPath(baseDatabaseURL, schemaName)

	adminConn, err := pgx.Connect(ctx, baseDatabaseURL)
	if err == nil {
		_, err = adminConn.Exec(ctx, "CREATE SCHEMA "+pgx.Identifier{schemaName}.Sanitize())
		_ = adminConn.Close(ctx)
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "unable to create PostgreSQL test schema: %v\n", err)
		os.Exit(1)
	}

	dropSchema := func() {
		conn, dropErr := pgx.Connect(ctx, baseDatabaseURL)
		if dropErr != nil {
			fmt.Fprintf(os.Stderr, "unable to connect to drop test schema %s: %v\n", schemaName, dropErr)
			return
		}
		defer conn.Close(ctx)
		if _, dropErr = conn.Exec(ctx, "DROP SCHEMA IF EXISTS "+pgx.Identifier{schemaName}.Sanitize()+" CASCADE"); dropErr != nil {
			fmt.Fprintf(os.Stderr, "unable to drop test schema %s: %v\n", schemaName, dropErr)
		}
	}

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
		dropSchema()
		fmt.Fprintf(os.Stderr, "unable to prepare PostgreSQL integration database: %v\n", err)
		os.Exit(1)
	}

	exitCode := m.Run()
	testPool.Close()
	dropSchema()
	os.Exit(exitCode)
}

func withSearchPath(databaseURL, schemaName string) string {
	searchPath := schemaName + ",public"
	parsed, err := url.Parse(databaseURL)
	if err == nil && parsed.Scheme != "" {
		query := parsed.Query()
		query.Set("search_path", searchPath)
		parsed.RawQuery = query.Encode()
		return parsed.String()
	}
	return strings.TrimSpace(databaseURL) + " search_path=" + searchPath
}

func ensureTestSchema(ctx context.Context) error {
	_, filename, _, ok := runtime.Caller(0)
	if !ok {
		return fmt.Errorf("locate postgres_test.go")
	}
	migrationsDir := filepath.Join(filepath.Dir(filename), "..", "..", "db", "migrations")
	entries, err := os.ReadDir(migrationsDir)
	if err != nil {
		return fmt.Errorf("read migrations directory: %w", err)
	}

	var upMigrations []string
	for _, entry := range entries {
		if !entry.IsDir() && strings.HasSuffix(entry.Name(), ".up.sql") {
			upMigrations = append(upMigrations, entry.Name())
		}
	}
	slices.Sort(upMigrations)

	for _, name := range upMigrations {
		migration, err := os.ReadFile(filepath.Join(migrationsDir, name))
		if err != nil {
			return fmt.Errorf("read migration %s: %w", name, err)
		}
		if _, err := testPool.Exec(ctx, string(migration)); err != nil {
			return fmt.Errorf("apply migration %s: %w", name, err)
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
		ChecksumSHA256:   fmt.Sprintf("%x", sha256.Sum256(id[:])),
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
	require.Len(t, []rune(lastError), MaxErrorMessageRunes)
}

func TestFailOutboxEventMarksEventTaskAndDocumentFailed(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	document, task, event := createQueuedOutboxRecords(t, repo)

	claimed, err := repo.ClaimOutboxEvents(ctx, time.Now().UTC(), time.Minute, 1)
	require.NoError(t, err)
	require.Len(t, claimed, 1)

	now := time.Now().UTC()
	longMsg := strings.Repeat("界", 2048)
	require.NoError(t, repo.FailOutboxEvent(ctx, event.ID, now, longMsg))

	assertOutboxStatusAndLease(t, event.ID, "failed", false)

	var lastError string
	require.NoError(t, testPool.QueryRow(ctx,
		`SELECT last_error FROM outbox_events WHERE id = $1`, event.ID).Scan(&lastError))
	require.Len(t, []rune(lastError), MaxErrorMessageRunes)

	var taskStatus, taskError string
	require.NoError(t, testPool.QueryRow(ctx,
		`SELECT status, error_message FROM tasks WHERE id = $1`, task.ID).Scan(&taskStatus, &taskError))
	require.Equal(t, TaskStatusFailed, taskStatus)
	require.Equal(t, lastError, taskError)

	var docStatus, docError string
	require.NoError(t, testPool.QueryRow(ctx,
		`SELECT status, error_message FROM documents WHERE id = $1`, document.ID).Scan(&docStatus, &docError))
	require.Equal(t, DocumentStatusFailed, docStatus)
	require.Equal(t, lastError, docError)
}

func TestFailOutboxEventRejectsNonProcessingEvent(t *testing.T) {
	repo := newPostgresRepository(t)
	_, _, event := createQueuedOutboxRecords(t, repo)

	require.Error(t, repo.FailOutboxEvent(context.Background(), event.ID, time.Now().UTC(), "invalid payload"))
	assertOutboxStatusAndLease(t, event.ID, "pending", false)
}

func TestClaimOutboxEventsSkipsFailedEvents(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	_, _, event := createQueuedOutboxRecords(t, repo)

	claimed, err := repo.ClaimOutboxEvents(ctx, time.Now().UTC(), time.Minute, 1)
	require.NoError(t, err)
	require.Len(t, claimed, 1)

	require.NoError(t, repo.FailOutboxEvent(ctx, event.ID, time.Now().UTC(), "invalid payload"))

	next, err := repo.ClaimOutboxEvents(ctx, time.Now().UTC().Add(24*time.Hour), time.Minute, 10)
	require.NoError(t, err)
	require.Empty(t, next)
}

func TestRetryFailedDocumentResetsFailedOutboxEvent(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	document, task, event := createQueuedOutboxRecords(t, repo)

	claimed, err := repo.ClaimOutboxEvents(ctx, time.Now().UTC(), time.Minute, 1)
	require.NoError(t, err)
	require.Len(t, claimed, 1)

	require.NoError(t, repo.FailOutboxEvent(ctx, event.ID, time.Now().UTC(), "invalid payload"))

	detail, err := repo.RetryFailedDocument(ctx, document.TenantID, document.ID)
	require.NoError(t, err)
	require.Equal(t, DocumentStatusPending, detail.Status)
	require.Equal(t, PipelineStatusProcessing, detail.PipelineStatus)
	require.Equal(t, TaskStatusQueued, detail.Stages.Parse.Status)
	require.Equal(t, 0, detail.Stages.Parse.Attempts)
	assertOutboxForTask(t, task.ID, "document.process", "pending", 0, false)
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

func TestDeriveDocumentPipelineStates(t *testing.T) {
	corruptPDF := "corrupt pdf"
	modelError := "model error"

	newlyUploaded := DefaultDocumentStages()
	newlyUploaded.Parse.Status = TaskStatusQueued

	parserCompleted := DefaultDocumentStages()
	parserCompleted.Parse.Status = TaskStatusCompleted
	parserCompleted.Chunk.Status = TaskStatusQueued

	allCompleted := DefaultDocumentStages()
	allCompleted.Parse.Status = TaskStatusCompleted
	allCompleted.Chunk.Status = TaskStatusCompleted
	allCompleted.Embed.Status = TaskStatusCompleted

	parserFailed := DefaultDocumentStages()
	parserFailed.Parse.Status = TaskStatusFailed

	downstreamFailed := DefaultDocumentStages()
	downstreamFailed.Parse.Status = TaskStatusCompleted
	downstreamFailed.Chunk.Status = TaskStatusCompleted
	downstreamFailed.Embed.Status = TaskStatusFailed
	downstreamFailed.Embed.ErrorMessage = &modelError

	cases := []struct {
		name         string
		docStatus    string
		docError     *string
		stages       DocumentStages
		wantPipeline string
		wantError    *string
	}{
		{
			name:         "newly uploaded",
			docStatus:    DocumentStatusPending,
			stages:       newlyUploaded,
			wantPipeline: PipelineStatusProcessing,
			wantError:    nil,
		},
		{
			name:         "parser completed waiting for chunk",
			docStatus:    DocumentStatusCompleted,
			stages:       parserCompleted,
			wantPipeline: PipelineStatusProcessing,
			wantError:    nil,
		},
		{
			name:         "all stages completed",
			docStatus:    DocumentStatusCompleted,
			stages:       allCompleted,
			wantPipeline: PipelineStatusReady,
			wantError:    nil,
		},
		{
			name:         "parser failed",
			docStatus:    DocumentStatusFailed,
			docError:     &corruptPDF,
			stages:       parserFailed,
			wantPipeline: PipelineStatusFailed,
			wantError:    &corruptPDF,
		},
		{
			name:         "downstream embed failed",
			docStatus:    DocumentStatusCompleted,
			stages:       downstreamFailed,
			wantPipeline: PipelineStatusFailed,
			wantError:    &modelError,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			pipeline, errMsg := DeriveDocumentPipeline(tc.docStatus, tc.docError, tc.stages)
			require.Equal(t, tc.wantPipeline, pipeline)
			require.Equal(t, tc.wantError, errMsg)
		})
	}
}

func completeTask(t *testing.T, taskID uuid.UUID) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`UPDATE tasks SET status = $2, updated_at = NOW() WHERE id = $1`,
		taskID, TaskStatusCompleted)
	require.NoError(t, err)
}

func failTask(t *testing.T, taskID uuid.UUID, message string) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`UPDATE tasks SET status = $2, error_message = $3, updated_at = NOW() WHERE id = $1`,
		taskID, TaskStatusFailed, message)
	require.NoError(t, err)
}

func insertDocumentPage(t *testing.T, documentID uuid.UUID, pageNumber int, text string) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`INSERT INTO document_pages (document_id, page_number, text_content) VALUES ($1, $2, $3)`,
		documentID, pageNumber, text)
	require.NoError(t, err)
}

func insertDocumentChunk(t *testing.T, documentID uuid.UUID, chunkIndex int, text string) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`INSERT INTO document_chunks (document_id, chunk_index, text_content, page_start, page_end, char_start, char_end, content_hash, chunker_version)
		VALUES ($1, $2, $3, 1, 1, 0, 1, $4, 'test')`,
		documentID, chunkIndex, text, strings.Repeat("0", 64))
	require.NoError(t, err)
}

func zeroVector384() string {
	parts := make([]string, 384)
	for i := range parts {
		parts[i] = "0"
	}
	return "[" + strings.Join(parts, ",") + "]"
}

func insertDocumentEmbedding(t *testing.T, documentID uuid.UUID, chunkIndex int) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`INSERT INTO document_embeddings (document_id, chunk_index, embedding, content_hash, model_name, embedder_version)
		VALUES ($1, $2, $3::vector, $4, 'all-MiniLM-L6-v2', 'test')`,
		documentID, chunkIndex, zeroVector384(), strings.Repeat("0", 64))
	require.NoError(t, err)
}

func failTaskWithAttempts(t *testing.T, taskID uuid.UUID, message string, attempts int) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`UPDATE tasks SET status = $2, error_message = $3, attempts = $4, updated_at = NOW() WHERE id = $1`,
		taskID, TaskStatusFailed, message, attempts)
	require.NoError(t, err)
}

func updateDocumentStatusAndError(t *testing.T, documentID uuid.UUID, status, message string) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`UPDATE documents SET status = $2, error_message = $3, updated_at = NOW() WHERE id = $1`,
		documentID, status, message)
	require.NoError(t, err)
}

func publishOutboxEvent(t *testing.T, eventID uuid.UUID) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`UPDATE outbox_events SET status = 'published', published_at = NOW() WHERE id = $1`, eventID)
	require.NoError(t, err)
}

func createTask(t *testing.T, tenantID, documentID uuid.UUID, taskType, status string, attempts int, payload string) uuid.UUID {
	t.Helper()
	id := uuid.New()
	_, err := testPool.Exec(context.Background(),
		`INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts, payload, queued_at)
		 VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, CASE WHEN $5 = 'queued' THEN NOW() ELSE NULL END)`,
		id, tenantID, documentID, taskType, status, attempts, payload)
	require.NoError(t, err)
	return id
}

func createOutboxEvent(t *testing.T, taskID uuid.UUID, eventType, status string) uuid.UUID {
	t.Helper()
	id := uuid.New()
	publishedAt := "NULL"
	if status == "published" {
		publishedAt = "NOW()"
	}
	_, err := testPool.Exec(context.Background(),
		fmt.Sprintf(`INSERT INTO outbox_events (id, task_id, event_type, payload, status, attempts, available_at, published_at)
		 VALUES ($1, $2, $3, '{}', $4, 0, NOW(), %s)`, publishedAt),
		id, taskID, eventType, status)
	require.NoError(t, err)
	return id
}

func assertOutboxForTask(t *testing.T, taskID uuid.UUID, eventType, expectedStatus string, expectedAttempts int, leaseExpected bool) {
	t.Helper()
	var status string
	var attempts int
	var publishedAt *time.Time
	var lastError *string
	var lockedUntil *time.Time
	err := testPool.QueryRow(context.Background(),
		`SELECT status, attempts, published_at, last_error, locked_until FROM outbox_events WHERE task_id = $1 AND event_type = $2`,
		taskID, eventType).Scan(&status, &attempts, &publishedAt, &lastError, &lockedUntil)
	require.NoError(t, err)
	require.Equal(t, expectedStatus, status)
	require.Equal(t, expectedAttempts, attempts)
	require.Nil(t, publishedAt)
	require.Nil(t, lastError)
	require.Equal(t, leaseExpected, lockedUntil != nil)
}

func requireTaskPayload(t *testing.T, taskID uuid.UUID, expected string) {
	t.Helper()
	var payload string
	err := testPool.QueryRow(context.Background(),
		`SELECT payload::text FROM tasks WHERE id = $1`, taskID).Scan(&payload)
	require.NoError(t, err)
	require.JSONEq(t, expected, payload)
}

func updateDocumentStatus(t *testing.T, documentID uuid.UUID, status string) {
	t.Helper()
	_, err := testPool.Exec(context.Background(),
		`UPDATE documents SET status = $2, updated_at = NOW() WHERE id = $1`,
		documentID, status)
	require.NoError(t, err)
}

func TestGetAndListDocumentsAcrossPipelineStagesAndTenants(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)
	otherTenantID := insertActiveTenant(t)

	document := newPendingDocument(tenantID)
	task := newQueuedTask(tenantID, document.ID)
	event := newOutboxEvent(task.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, document, task, event))

	_, err := repo.GetDocument(ctx, tenantID, uuid.New())
	require.ErrorIs(t, err, ErrDocumentNotFound)

	_, err = repo.GetDocument(ctx, otherTenantID, document.ID)
	require.ErrorIs(t, err, ErrDocumentNotFound)

	detail, err := repo.GetDocument(ctx, tenantID, document.ID)
	require.NoError(t, err)
	require.Equal(t, DocumentStatusPending, detail.Status)
	require.Equal(t, PipelineStatusProcessing, detail.PipelineStatus)
	require.Nil(t, detail.ErrorMessage)
	require.Equal(t, TaskStatusQueued, detail.Stages.Parse.Status)
	require.Nil(t, detail.Stages.Parse.TaskID)
	require.Equal(t, TaskStatusPending, detail.Stages.Chunk.Status)
	require.Nil(t, detail.Stages.Chunk.TaskID)
	require.Equal(t, TaskStatusPending, detail.Stages.Embed.Status)
	require.Nil(t, detail.Stages.Embed.TaskID)
	require.Equal(t, 0, detail.PageCount)
	require.Equal(t, 0, detail.ChunkCount)
	require.Equal(t, 0, detail.EmbeddingCount)

	completeTask(t, task.ID)
	updateDocumentStatus(t, document.ID, DocumentStatusCompleted)

	chunkTaskID := uuid.New()
	_, err = testPool.Exec(ctx,
		`INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts) VALUES ($1, $2, $3, 'document.chunk', $4, 0)`,
		chunkTaskID, tenantID, document.ID, TaskStatusCompleted)
	require.NoError(t, err)

	embedTaskID := uuid.New()
	_, err = testPool.Exec(ctx,
		`INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts) VALUES ($1, $2, $3, 'document.embed', $4, 0)`,
		embedTaskID, tenantID, document.ID, TaskStatusCompleted)
	require.NoError(t, err)

	insertDocumentPage(t, document.ID, 1, "page one")
	insertDocumentChunk(t, document.ID, 0, "chunk zero")
	insertDocumentChunk(t, document.ID, 1, "chunk one")
	insertDocumentEmbedding(t, document.ID, 0)
	insertDocumentEmbedding(t, document.ID, 1)

	detail, err = repo.GetDocument(ctx, tenantID, document.ID)
	require.NoError(t, err)
	require.Equal(t, PipelineStatusReady, detail.PipelineStatus)
	require.Equal(t, 1, detail.PageCount)
	require.Equal(t, 2, detail.ChunkCount)
	require.Equal(t, 2, detail.EmbeddingCount)
	require.NotNil(t, detail.Stages.Parse.TaskID)
	require.Equal(t, task.ID, *detail.Stages.Parse.TaskID)
	require.NotNil(t, detail.Stages.Parse.UpdatedAt)
	require.NotNil(t, detail.Stages.Chunk.TaskID)
	require.Equal(t, chunkTaskID, *detail.Stages.Chunk.TaskID)
	require.NotNil(t, detail.Stages.Chunk.UpdatedAt)
	require.NotNil(t, detail.Stages.Embed.TaskID)
	require.Equal(t, embedTaskID, *detail.Stages.Embed.TaskID)
	require.NotNil(t, detail.Stages.Embed.UpdatedAt)

	otherDocument := newPendingDocument(otherTenantID)
	otherTask := newQueuedTask(otherTenantID, otherDocument.ID)
	otherEvent := newOutboxEvent(otherTask.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, otherDocument, otherTask, otherEvent))

	summaries, err := repo.ListDocuments(ctx, tenantID, 10, nil)
	require.NoError(t, err)
	require.Len(t, summaries, 1)
	require.Equal(t, document.ID, summaries[0].ID)
	require.Equal(t, PipelineStatusReady, summaries[0].PipelineStatus)
	require.Nil(t, summaries[0].ErrorMessage)

	summaries, err = repo.ListDocuments(ctx, otherTenantID, 10, nil)
	require.NoError(t, err)
	require.Len(t, summaries, 1)
	require.Equal(t, otherTenantID, summaries[0].TenantID)
	require.Equal(t, PipelineStatusProcessing, summaries[0].PipelineStatus)

	summaries, err = repo.ListDocuments(ctx, tenantID, 0, nil)
	require.NoError(t, err)
	require.Empty(t, summaries)

	emptySummaries, err := repo.ListDocuments(ctx, uuid.New(), 10, nil)
	require.NoError(t, err)
	require.Empty(t, emptySummaries)
}

func TestDeleteTerminalDocumentBlocksProcessingAndCascadesWhenReadyOrFailed(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)
	otherTenantID := insertActiveTenant(t)

	document := newPendingDocument(tenantID)
	task := newQueuedTask(tenantID, document.ID)
	event := newOutboxEvent(task.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, document, task, event))

	_, err := repo.DeleteTerminalDocument(ctx, tenantID, uuid.New())
	require.ErrorIs(t, err, ErrDocumentNotFound)

	otherDocument := newPendingDocument(otherTenantID)
	otherTask := newQueuedTask(otherTenantID, otherDocument.ID)
	otherEvent := newOutboxEvent(otherTask.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, otherDocument, otherTask, otherEvent))

	_, err = repo.DeleteTerminalDocument(ctx, tenantID, otherDocument.ID)
	require.ErrorIs(t, err, ErrDocumentNotFound)
	require.True(t, repositoryHasDocument(t, otherDocument.ID))

	_, err = repo.DeleteTerminalDocument(ctx, tenantID, document.ID)
	require.ErrorIs(t, err, ErrDocumentProcessing)
	require.True(t, repositoryHasDocument(t, document.ID))
	require.True(t, repositoryHasTask(t, task.ID))

	completeTask(t, task.ID)
	updateDocumentStatus(t, document.ID, DocumentStatusCompleted)

	chunkTaskID := uuid.New()
	_, err = testPool.Exec(ctx,
		`INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts) VALUES ($1, $2, $3, 'document.chunk', $4, 0)`,
		chunkTaskID, tenantID, document.ID, TaskStatusQueued)
	require.NoError(t, err)

	_, err = repo.DeleteTerminalDocument(ctx, tenantID, document.ID)
	require.ErrorIs(t, err, ErrDocumentProcessing)
	require.True(t, repositoryHasDocument(t, document.ID))

	failTask(t, chunkTaskID, "chunker error")

	path, err := repo.DeleteTerminalDocument(ctx, tenantID, document.ID)
	require.NoError(t, err)
	require.Equal(t, document.StoragePath, path)
	require.False(t, repositoryHasDocument(t, document.ID))
	require.False(t, repositoryHasTask(t, task.ID))
	require.False(t, repositoryHasTask(t, chunkTaskID))

	readyDoc := newPendingDocument(tenantID)
	readyTask := newQueuedTask(tenantID, readyDoc.ID)
	readyEvent := newOutboxEvent(readyTask.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, readyDoc, readyTask, readyEvent))
	completeTask(t, readyTask.ID)
	updateDocumentStatus(t, readyDoc.ID, DocumentStatusCompleted)

	readyChunkTaskID := uuid.New()
	_, err = testPool.Exec(ctx,
		`INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts) VALUES ($1, $2, $3, 'document.chunk', $4, 0)`,
		readyChunkTaskID, tenantID, readyDoc.ID, TaskStatusCompleted)
	require.NoError(t, err)

	readyEmbedTaskID := uuid.New()
	_, err = testPool.Exec(ctx,
		`INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts) VALUES ($1, $2, $3, 'document.embed', $4, 0)`,
		readyEmbedTaskID, tenantID, readyDoc.ID, TaskStatusCompleted)
	require.NoError(t, err)

	insertDocumentPage(t, readyDoc.ID, 1, "page")
	insertDocumentChunk(t, readyDoc.ID, 0, "chunk")
	insertDocumentEmbedding(t, readyDoc.ID, 0)

	outboxID := uuid.New()
	_, err = testPool.Exec(ctx,
		`INSERT INTO outbox_events (id, task_id, event_type, payload, status, attempts) VALUES ($1, $2, 'document.chunk', '{}', 'pending', 0)`,
		outboxID, readyChunkTaskID)
	require.NoError(t, err)

	path, err = repo.DeleteTerminalDocument(ctx, tenantID, readyDoc.ID)
	require.NoError(t, err)
	require.Equal(t, readyDoc.StoragePath, path)
	require.False(t, repositoryHasDocument(t, readyDoc.ID))
	require.False(t, repositoryHasTask(t, readyTask.ID))
	require.False(t, repositoryHasTask(t, readyChunkTaskID))
	require.False(t, repositoryHasTask(t, readyEmbedTaskID))

	var outboxExists bool
	require.NoError(t, testPool.QueryRow(ctx,
		`SELECT EXISTS (SELECT 1 FROM outbox_events WHERE id = $1)`, outboxID).Scan(&outboxExists))
	require.False(t, outboxExists)

	var pageExists bool
	require.NoError(t, testPool.QueryRow(ctx,
		`SELECT EXISTS (SELECT 1 FROM document_pages WHERE document_id = $1)`, readyDoc.ID).Scan(&pageExists))
	require.False(t, pageExists)

	var chunkExists bool
	require.NoError(t, testPool.QueryRow(ctx,
		`SELECT EXISTS (SELECT 1 FROM document_chunks WHERE document_id = $1)`, readyDoc.ID).Scan(&chunkExists))
	require.False(t, chunkExists)

	var embeddingExists bool
	require.NoError(t, testPool.QueryRow(ctx,
		`SELECT EXISTS (SELECT 1 FROM document_embeddings WHERE document_id = $1)`, readyDoc.ID).Scan(&embeddingExists))
	require.False(t, embeddingExists)
}

func TestRetryFailedDocumentAcrossStagesAndRejections(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)
	otherTenantID := insertActiveTenant(t)

	document := newPendingDocument(tenantID)
	task := newQueuedTask(tenantID, document.ID)
	event := newOutboxEvent(task.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, document, task, event))

	_, err := repo.RetryFailedDocument(ctx, tenantID, uuid.New())
	require.ErrorIs(t, err, ErrDocumentNotFound)

	otherDocument := newPendingDocument(otherTenantID)
	otherTask := newQueuedTask(otherTenantID, otherDocument.ID)
	otherEvent := newOutboxEvent(otherTask.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, otherDocument, otherTask, otherEvent))
	_, err = repo.RetryFailedDocument(ctx, tenantID, otherDocument.ID)
	require.ErrorIs(t, err, ErrDocumentNotFound)

	// Retry parse stage.
	failTaskWithAttempts(t, task.ID, "corrupt", 3)
	updateDocumentStatusAndError(t, document.ID, DocumentStatusFailed, "corrupt")
	publishOutboxEvent(t, event.ID)

	detail, err := repo.RetryFailedDocument(ctx, tenantID, document.ID)
	require.NoError(t, err)
	require.Equal(t, DocumentStatusPending, detail.Status)
	require.Equal(t, PipelineStatusProcessing, detail.PipelineStatus)
	require.Nil(t, detail.ErrorMessage)
	require.Equal(t, TaskStatusQueued, detail.Stages.Parse.Status)
	require.Equal(t, 0, detail.Stages.Parse.Attempts)
	require.Nil(t, detail.Stages.Parse.ErrorMessage)
	assertOutboxForTask(t, task.ID, "document.process", "pending", 0, false)

	// Retry chunk stage.
	completeTask(t, task.ID)
	updateDocumentStatus(t, document.ID, DocumentStatusCompleted)
	insertDocumentPage(t, document.ID, 1, "page one")

	chunkTaskID := createTask(t, tenantID, document.ID, "document.chunk", TaskStatusFailed, 3, `{"chunk_size_chars":4000}`)
	createOutboxEvent(t, chunkTaskID, "document.chunk", "published")

	detail, err = repo.RetryFailedDocument(ctx, tenantID, document.ID)
	require.NoError(t, err)
	require.Equal(t, DocumentStatusCompleted, detail.Status)
	require.Equal(t, PipelineStatusProcessing, detail.PipelineStatus)
	require.Equal(t, 1, detail.PageCount)
	require.Equal(t, TaskStatusCompleted, detail.Stages.Parse.Status)
	require.Equal(t, TaskStatusQueued, detail.Stages.Chunk.Status)
	require.Equal(t, 0, detail.Stages.Chunk.Attempts)
	requireTaskPayload(t, chunkTaskID, `{"chunk_size_chars":4000}`)
	assertOutboxForTask(t, chunkTaskID, "document.chunk", "pending", 0, false)

	// Retry embed stage.
	completeTask(t, chunkTaskID)
	insertDocumentChunk(t, document.ID, 0, "chunk zero")

	embedTaskID := createTask(t, tenantID, document.ID, "document.embed", TaskStatusFailed, 3, `{"model_name":"all-MiniLM-L6-v2"}`)
	createOutboxEvent(t, embedTaskID, "document.embed", "published")

	detail, err = repo.RetryFailedDocument(ctx, tenantID, document.ID)
	require.NoError(t, err)
	require.Equal(t, 1, detail.ChunkCount)
	require.Equal(t, TaskStatusQueued, detail.Stages.Embed.Status)
	require.Equal(t, 0, detail.Stages.Embed.Attempts)
	requireTaskPayload(t, embedTaskID, `{"model_name":"all-MiniLM-L6-v2"}`)
	assertOutboxForTask(t, embedTaskID, "document.embed", "pending", 0, false)

	// Document is ready.
	completeTask(t, embedTaskID)
	insertDocumentEmbedding(t, document.ID, 0)

	_, err = repo.RetryFailedDocument(ctx, tenantID, document.ID)
	require.ErrorIs(t, err, ErrDocumentAlreadyReady)
}

func TestFailStaleProcessingTasksMarksTimedOutTasksAndParseDocuments(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)
	now := time.Now().UTC()

	doc1 := newPendingDocument(tenantID)
	task1 := newQueuedTask(tenantID, doc1.ID)
	event1 := newOutboxEvent(task1.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, doc1, task1, event1))
	_, err := testPool.Exec(ctx,
		`UPDATE tasks SET status = 'processing', updated_at = $2 WHERE id = $1`,
		task1.ID, now.Add(-10*time.Minute))
	require.NoError(t, err)
	_, err = testPool.Exec(ctx,
		`UPDATE documents SET status = 'processing' WHERE id = $1`, doc1.ID)
	require.NoError(t, err)

	doc2 := newPendingDocument(tenantID)
	task2 := newQueuedTask(tenantID, doc2.ID)
	event2 := newOutboxEvent(task2.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, doc2, task2, event2))
	completeTask(t, task2.ID)
	updateDocumentStatus(t, doc2.ID, DocumentStatusCompleted)
	chunkTaskID := createTask(t, tenantID, doc2.ID, "document.chunk", TaskStatusProcessing, 0, `{}`)
	_, err = testPool.Exec(ctx,
		`UPDATE tasks SET updated_at = $2 WHERE id = $1`,
		chunkTaskID, now.Add(-10*time.Minute))
	require.NoError(t, err)

	doc3 := newPendingDocument(tenantID)
	task3 := newQueuedTask(tenantID, doc3.ID)
	event3 := newOutboxEvent(task3.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, doc3, task3, event3))
	_, err = testPool.Exec(ctx,
		`UPDATE tasks SET status = 'processing', updated_at = $2 WHERE id = $1`,
		task3.ID, now.Add(-1*time.Minute))
	require.NoError(t, err)

	count, err := repo.FailStaleProcessingTasks(ctx, now.Add(-5*time.Minute), now, 10)
	require.NoError(t, err)
	require.Equal(t, 2, count)

	detail1, err := repo.GetDocument(ctx, tenantID, doc1.ID)
	require.NoError(t, err)
	require.Equal(t, DocumentStatusFailed, detail1.Status)
	require.Equal(t, PipelineStatusFailed, detail1.PipelineStatus)
	require.NotNil(t, detail1.ErrorMessage)
	require.Equal(t, StaleTaskErrorMessage, *detail1.ErrorMessage)
	require.Equal(t, TaskStatusFailed, detail1.Stages.Parse.Status)

	detail2, err := repo.GetDocument(ctx, tenantID, doc2.ID)
	require.NoError(t, err)
	require.Equal(t, DocumentStatusCompleted, detail2.Status)
	require.Equal(t, PipelineStatusFailed, detail2.PipelineStatus)
	require.NotNil(t, detail2.ErrorMessage)
	require.Equal(t, StaleTaskErrorMessage, *detail2.ErrorMessage)
	require.Equal(t, TaskStatusFailed, detail2.Stages.Chunk.Status)

	detail3, err := repo.GetDocument(ctx, tenantID, doc3.ID)
	require.NoError(t, err)
	require.Equal(t, PipelineStatusProcessing, detail3.PipelineStatus)
}

func TestIncrementRateLimitWindowCountsResetsAndIsolates(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantA := insertActiveTenant(t)
	tenantB := insertActiveTenant(t)
	w0 := time.Date(2026, 11, 12, 12, 0, 0, 0, time.UTC)
	w1 := w0.Add(time.Minute)

	increment := func(tenantID uuid.UUID, bucket string, windowStart time.Time) int {
		t.Helper()
		count, err := repo.IncrementRateLimitWindow(ctx, tenantID, bucket, windowStart)
		require.NoError(t, err)
		return count
	}

	require.Equal(t, 1, increment(tenantA, "answer", w0))
	require.Equal(t, 2, increment(tenantA, "answer", w0))
	require.Equal(t, 1, increment(tenantA, "search", w0), "buckets are independent")
	require.Equal(t, 1, increment(tenantB, "answer", w0), "tenants are independent")
	require.Equal(t, 1, increment(tenantA, "answer", w1), "a newer window resets the counter")
	require.Equal(t, 2, increment(tenantA, "answer", w0), "an older window (clock skew) counts in the current window")
	require.Equal(t, 3, increment(tenantA, "answer", w1))

	var storedWindow time.Time
	require.NoError(t, testPool.QueryRow(ctx,
		`SELECT window_start FROM tenant_rate_limits WHERE tenant_id = $1 AND bucket = 'answer'`,
		tenantA).Scan(&storedWindow))
	require.True(t, storedWindow.Equal(w1), "window_start never moves backwards")
}

func TestIncrementRateLimitWindowIsAtomicUnderConcurrency(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)
	windowStart := time.Date(2026, 11, 12, 12, 0, 0, 0, time.UTC)

	const workers = 20
	results := make([]int, workers)
	errs := make([]error, workers)
	var wg sync.WaitGroup
	for i := 0; i < workers; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			results[i], errs[i] = repo.IncrementRateLimitWindow(ctx, tenantID, "upload", windowStart)
		}(i)
	}
	wg.Wait()

	for _, err := range errs {
		require.NoError(t, err)
	}
	sort.Ints(results)
	expected := make([]int, workers)
	for i := range expected {
		expected[i] = i + 1
	}
	require.Equal(t, expected, results)
}

func TestIncrementRateLimitWindowRejectsUnknownBucket(t *testing.T) {
	repo := newPostgresRepository(t)
	tenantID := insertActiveTenant(t)

	_, err := repo.IncrementRateLimitWindow(context.Background(), tenantID, "documents", time.Now().UTC().Truncate(time.Minute))
	require.Error(t, err)
}

func TestCreateDocumentTaskAndOutboxRejectsDuplicateChecksumForSameTenant(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)
	checksum := strings.Repeat("b", 64)

	firstDoc := newPendingDocument(tenantID)
	firstDoc.ChecksumSHA256 = checksum
	firstTask := newQueuedTask(tenantID, firstDoc.ID)
	firstEvent := newOutboxEvent(firstTask.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, firstDoc, firstTask, firstEvent))

	secondDoc := newPendingDocument(tenantID)
	secondDoc.ChecksumSHA256 = checksum
	secondTask := newQueuedTask(tenantID, secondDoc.ID)
	secondEvent := newOutboxEvent(secondTask.ID)

	err := repo.CreateDocumentTaskAndOutbox(ctx, secondDoc, secondTask, secondEvent)
	require.ErrorIs(t, err, ErrDuplicateDocument)

	var dupErr *DuplicateDocumentError
	require.ErrorAs(t, err, &dupErr)
	require.Equal(t, firstDoc.ID, dupErr.DocumentID)

	var docCount, taskCount, outboxCount int
	require.NoError(t, testPool.QueryRow(ctx, `SELECT COUNT(*) FROM documents WHERE tenant_id = $1`, tenantID).Scan(&docCount))
	require.NoError(t, testPool.QueryRow(ctx, `SELECT COUNT(*) FROM tasks WHERE tenant_id = $1`, tenantID).Scan(&taskCount))
	require.NoError(t, testPool.QueryRow(ctx, `SELECT COUNT(*) FROM outbox_events WHERE task_id IN (SELECT id FROM tasks WHERE tenant_id = $1)`, tenantID).Scan(&outboxCount))
	require.Equal(t, 1, docCount)
	require.Equal(t, 1, taskCount)
	require.Equal(t, 1, outboxCount)
}

func TestCreateDocumentTaskAndOutboxAllowsSameChecksumAcrossTenants(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantA := insertActiveTenant(t)
	tenantB := insertActiveTenant(t)
	checksum := strings.Repeat("c", 64)

	docA := newPendingDocument(tenantA)
	docA.ChecksumSHA256 = checksum
	taskA := newQueuedTask(tenantA, docA.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, docA, taskA, newOutboxEvent(taskA.ID)))

	docB := newPendingDocument(tenantB)
	docB.ChecksumSHA256 = checksum
	taskB := newQueuedTask(tenantB, docB.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, docB, taskB, newOutboxEvent(taskB.ID)))
}

func TestCreateDocumentTaskAndOutboxAllowsReuploadAfterTerminalDelete(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)
	checksum := strings.Repeat("d", 64)

	firstDoc := newPendingDocument(tenantID)
	firstDoc.ChecksumSHA256 = checksum
	parseTask := newQueuedTask(tenantID, firstDoc.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, firstDoc, parseTask, newOutboxEvent(parseTask.ID)))

	updateDocumentStatus(t, firstDoc.ID, DocumentStatusCompleted)
	completeTask(t, parseTask.ID)
	createTask(t, tenantID, firstDoc.ID, "document.chunk", TaskStatusCompleted, 1, `{}`)
	createTask(t, tenantID, firstDoc.ID, "document.embed", TaskStatusCompleted, 1, `{}`)

	_, err := repo.DeleteTerminalDocument(ctx, tenantID, firstDoc.ID)
	require.NoError(t, err)

	secondDoc := newPendingDocument(tenantID)
	secondDoc.ChecksumSHA256 = checksum
	secondTask := newQueuedTask(tenantID, secondDoc.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, secondDoc, secondTask, newOutboxEvent(secondTask.ID)))
}

func TestCreateDocumentTaskAndOutboxAllowsMultipleEmptyChecksums(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)

	doc1 := newPendingDocument(tenantID)
	doc1.ChecksumSHA256 = ""
	task1 := newQueuedTask(tenantID, doc1.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, doc1, task1, newOutboxEvent(task1.ID)))

	doc2 := newPendingDocument(tenantID)
	doc2.ChecksumSHA256 = ""
	task2 := newQueuedTask(tenantID, doc2.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, doc2, task2, newOutboxEvent(task2.ID)))
}

func TestPostgresRepositoryDocumentMetadata(t *testing.T) {
	repo := newPostgresRepository(t)
	ctx := context.Background()
	tenantID := insertActiveTenant(t)
	otherTenantID := insertActiveTenant(t)

	doc1 := newPendingDocument(tenantID)
	doc1.Metadata = map[string]any{
		"department": "legal",
		"year":       float64(2026),
		"published":  true,
	}
	task1 := newQueuedTask(tenantID, doc1.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, doc1, task1, newOutboxEvent(task1.ID)))

	doc2 := newPendingDocument(tenantID)
	doc2.Metadata = map[string]any{
		"department": "finance",
		"year":       float64(2026),
	}
	task2 := newQueuedTask(tenantID, doc2.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, doc2, task2, newOutboxEvent(task2.ID)))

	otherDoc := newPendingDocument(otherTenantID)
	otherDoc.Metadata = map[string]any{
		"department": "legal",
		"year":       float64(2026),
	}
	otherTask := newQueuedTask(otherTenantID, otherDoc.ID)
	require.NoError(t, repo.CreateDocumentTaskAndOutbox(ctx, otherDoc, otherTask, newOutboxEvent(otherTask.ID)))

	detail, err := repo.GetDocument(ctx, tenantID, doc1.ID)
	require.NoError(t, err)
	require.Equal(t, doc1.Metadata, detail.Metadata)

	filtered, err := repo.ListDocuments(ctx, tenantID, 10, map[string]any{"department": "legal"})
	require.NoError(t, err)
	require.Len(t, filtered, 1)
	require.Equal(t, doc1.ID, filtered[0].ID)
	require.Equal(t, doc1.Metadata, filtered[0].Metadata)

	byYear, err := repo.ListDocuments(ctx, tenantID, 10, map[string]any{"year": float64(2026)})
	require.NoError(t, err)
	require.Len(t, byYear, 2)

	_, err = repo.UpdateDocumentMetadata(ctx, otherTenantID, doc1.ID, map[string]any{"department": "hr"})
	require.ErrorIs(t, err, ErrDocumentNotFound)

	_, err = repo.UpdateDocumentMetadata(ctx, tenantID, uuid.New(), map[string]any{"department": "hr"})
	require.ErrorIs(t, err, ErrDocumentNotFound)

	updated, err := repo.UpdateDocumentMetadata(ctx, tenantID, doc1.ID, map[string]any{"department": "hr"})
	require.NoError(t, err)
	require.Equal(t, map[string]any{"department": "hr"}, updated.Metadata)
	require.False(t, updated.UpdatedAt.Before(detail.UpdatedAt))

	cleared, err := repo.UpdateDocumentMetadata(ctx, tenantID, doc1.ID, map[string]any{})
	require.NoError(t, err)
	require.NotNil(t, cleared.Metadata)
	require.Empty(t, cleared.Metadata)
}
