package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"ragorchestrator/internal/admin"
	"ragorchestrator/internal/answer"
	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/config"
	"ragorchestrator/internal/documents"
	httpapi "ragorchestrator/internal/http"
	"ragorchestrator/internal/observability"
	"ragorchestrator/internal/processing"
	"ragorchestrator/internal/ratelimit"
	"ragorchestrator/internal/search"
	"ragorchestrator/internal/status"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"
	"ragorchestrator/internal/upload"
)

type publisherCloser interface {
	Close() error
}

type repositoryCloser interface {
	Close()
}

// dispatcherRunner is implemented by the outbox dispatcher: Run blocks until ctx is cancelled and returns the terminal error of the polling loop.
type dispatcherRunner interface {
	Run(ctx context.Context) error
}

func main() {
	if err := run(); err != nil {
		log.Fatal(err)
	}
}

func run() (runErr error) {
	cfg, err := config.Load()
	if err != nil {
		return fmt.Errorf("load configuration: %w", err)
	}
	if err := os.MkdirAll(cfg.UploadDir, 0o755); err != nil {
		return fmt.Errorf("create upload directory: %w", err)
	}

	repo, err := store.NewPostgresRepository(context.Background(), cfg.DatabaseURL)
	if err != nil {
		return fmt.Errorf("create repository: %w", err)
	}

	var publisherResource publisherCloser
	var dispatcherErrCh <-chan error
	var cancelDispatcher context.CancelFunc
	// Stop and wait for the dispatcher before closing the dependencies it uses.
	defer func() {
		if err := awaitDispatcherAndCloseResources(dispatcherErrCh, cancelDispatcher, publisherResource, repo); runErr == nil {
			runErr = err
		}
	}()

	publisher, err := processing.NewRabbitPublisher(context.Background(), processing.RabbitPublisherConfig{
		URL:               cfg.RabbitMQURL,
		Exchange:          cfg.RabbitMQExchange,
		ProcessQueue:      cfg.RabbitMQQueue,
		ProcessRoutingKey: cfg.RabbitMQKey,
		ChunkQueue:        cfg.RabbitMQChunkQueue,
		ChunkRoutingKey:   cfg.RabbitMQChunkKey,
		EmbedQueue:        cfg.RabbitMQEmbedQueue,
		EmbedRoutingKey:   cfg.RabbitMQEmbedKey,
	})
	if err != nil {
		return fmt.Errorf("create publisher: %w", err)
	}
	publisherResource, ok := publisher.(publisherCloser)
	if !ok {
		return errors.New("publisher does not support close")
	}

	searchClient, err := search.NewClient(cfg.SearchServiceURL, cfg.SearchServiceTimeout)
	if err != nil {
		return fmt.Errorf("create search client: %w", err)
	}

	answerClient, err := answer.NewClient(cfg.SearchServiceURL, cfg.AnswerServiceTimeout)
	if err != nil {
		return fmt.Errorf("create answer client: %w", err)
	}

	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	metrics := observability.NewMetrics()

	fileStorage := storage.NewLocalStorage(cfg.UploadDir)
	service := upload.NewService(repo, fileStorage).WithMaxUploadBytes(cfg.MaxUploadBytes)
	uploadHandler := auth.RequireTenant(repo, ratelimit.Middleware(repo, ratelimit.BucketUpload, cfg.RateLimitUploadPerMinute, time.Now, upload.NewHandler(service)))
	documentsHandler := auth.RequireTenant(repo, documents.NewHandler(repo, fileStorage, logger))
	searchHandler := auth.RequireTenant(repo, ratelimit.Middleware(repo, ratelimit.BucketSearch, cfg.RateLimitSearchPerMinute, time.Now, search.NewHandler(searchClient)))
	answerHandler := auth.RequireTenant(repo, ratelimit.Middleware(repo, ratelimit.BucketAnswer, cfg.RateLimitAnswerPerMinute, time.Now, answer.NewHandler(answerClient)))
	adminHandler := admin.NewHandler(repo, cfg.AdminAPIKey)
	statusHandler := status.NewHandler(repo, publisher, searchClient)
	metricsHandler := admin.RequireAdmin(cfg.AdminAPIKey, metrics.Handler())
	handler := observability.Middleware(
		logger,
		metrics,
		httpapi.NewRouter(uploadHandler, documentsHandler, searchHandler, answerHandler, adminHandler, statusHandler, metricsHandler),
	)

	dispatcher, err := processing.NewDispatcher(repo, publisher, processing.Config{
		PollInterval:          cfg.OutboxPollInterval,
		BatchSize:             cfg.OutboxBatchSize,
		Lease:                 cfg.OutboxLease,
		RetryBase:             time.Second,
		RetryMax:              time.Minute,
		TaskProcessingTimeout: cfg.TaskProcessingTimeout,
		Clock:                 time.Now,
		Logger:                logger,
		Metrics:               metrics,
	})
	if err != nil {
		return fmt.Errorf("create outbox dispatcher: %w", err)
	}

	server := newHTTPServer(cfg.HTTPAddr, handler)

	dispatcherCtx, cancel := context.WithCancel(context.Background())
	cancelDispatcher = cancel
	dispatcherErrCh = runDispatcher(dispatcherCtx, dispatcher)

	serveErrCh := make(chan error, 1)
	go func() {
		err := server.ListenAndServe()
		if errors.Is(err, http.ErrServerClosed) {
			serveErrCh <- nil
			return
		}
		serveErrCh <- err
	}()

	signalCh := make(chan os.Signal, 1)
	signal.Notify(signalCh, syscall.SIGINT, syscall.SIGTERM)
	defer signal.Stop(signalCh)

	var serveErr error
	select {
	case serveErr = <-serveErrCh:
	case <-signalCh:
	}

	// Shutdown order: cancel the dispatcher first, then shut the HTTP server
	// down with the existing timeout. The deferred cleanup waits for the
	// dispatcher goroutine to return before closing the publisher and
	// repository.
	if cancelDispatcher != nil {
		cancelDispatcher()
	}
	shutdownContext, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	shutdownErr := server.Shutdown(shutdownContext)
	cancel()
	if serveErr != nil {
		return fmt.Errorf("serve API: %w", serveErr)
	}
	if shutdownErr != nil {
		return fmt.Errorf("shutdown API: %w", shutdownErr)
	}
	return nil
}

func newHTTPServer(addr string, handler http.Handler) *http.Server {
	return &http.Server{
		Addr:              addr,
		Handler:           handler,
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
		WriteTimeout:      0, // Disabled so SSE answer streams are not cut off mid-response.
	}
}

// runDispatcher starts the dispatcher in a goroutine; the buffered channel lets it exit even if no reader awaits it.
func runDispatcher(ctx context.Context, dispatcher dispatcherRunner) <-chan error {
	errCh := make(chan error, 1)
	go func() {
		errCh <- dispatcher.Run(ctx)
	}()
	return errCh
}

// awaitDispatcherAndCloseResources cancels and joins the dispatcher (when started) before closing publisher and repo.
func awaitDispatcherAndCloseResources(dispatcherErrCh <-chan error, cancelDispatcher context.CancelFunc, publisher publisherCloser, repo repositoryCloser) error {
	if cancelDispatcher != nil {
		cancelDispatcher()
	}
	var dispatcherErr error
	if dispatcherErrCh != nil {
		dispatcherErr = <-dispatcherErrCh
	}
	firstErr := closeResources(publisher, repo)
	if firstErr == nil {
		firstErr = dispatcherErr
	}
	return firstErr
}

func closeResources(publisher publisherCloser, repo repositoryCloser) error {
	var firstErr error
	if publisher != nil {
		if err := publisher.Close(); err != nil {
			firstErr = err
		}
	}
	if repo != nil {
		repo.Close()
	}
	return firstErr
}
