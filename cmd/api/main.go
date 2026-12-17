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

// publisherCloser is an interface that defines a Close method for closing a publisher resource. It is used to ensure that the publisher can be properly closed when it is no longer needed, allowing for resource cleanup and preventing potential memory leaks or other issues related to open connections.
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
	// We use a deferred function to ensure that resources are closed properly, even if an error occurs during the execution of the run function. The deferred function first stops and waits for the outbox dispatcher (so it terminates before its dependencies disappear) and then closes the publisher and repository resources. If closing results in an error and there was no previous error (runErr is nil), it sets runErr to the error from closing the resources.
	defer func() {
		// The deferred function checks if the dispatcherErrCh and cancelDispatcher are not nil before calling awaitDispatcherAndCloseResources. This ensures that we only attempt to cancel and wait for the dispatcher if it was actually started. If the dispatcher was never started (due to an earlier error), we skip this step and proceed to close the publisher and repository resources directly.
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
		SLogger:               logger,
		Metrics:               metrics,
	})
	if err != nil {
		return fmt.Errorf("create outbox dispatcher: %w", err)
	}

	server := &http.Server{
		Addr:    cfg.HTTPAddr,
		Handler: handler,
	}

	// The dispatcher runs in a background goroutine so it never blocks API startup. Its context is cancelled during shutdown, and a transient polling failure is captured in the buffered channel instead of shutting the API down.
	dispatcherCtx, cancel := context.WithCancel(context.Background())
	cancelDispatcher = cancel
	dispatcherErrCh = runDispatcher(dispatcherCtx, dispatcher)

	// Start the server in a separate goroutine and listen for errors or shutdown signals. The server is started in a goroutine to allow the main function to continue executing and listen for shutdown signals. A channel (serveErrCh) is used to capture any errors that occur while starting the server. Another channel (signalCh) is used to listen for OS signals (SIGINT and SIGTERM) that indicate a request to shut down the server. The select statement waits for either an error from the server or a shutdown signal, and then initiates a graceful shutdown of the server with a timeout context.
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

// runDispatcher starts the dispatcher in a background goroutine bound to ctx and returns a buffered channel that receives the dispatcher's terminal error exactly once. The channel capacity of one lets the goroutine finish without a reader, so a transient polling failure never blocks or shuts down the API.
func runDispatcher(ctx context.Context, dispatcher dispatcherRunner) <-chan error {
	errCh := make(chan error, 1)
	go func() {
		errCh <- dispatcher.Run(ctx)
	}()
	return errCh
}

// awaitDispatcherAndCloseResources cancels the dispatcher, waits for its goroutine to return, and only then closes the publisher and repository. It tolerates a dispatcher that was never started (nil channel and cancel function) so early configuration or connection failures still close the remaining resources.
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

// closeResources attempts to close the publisher and repository resources, returning the first error encountered, if any. It checks if the publisher and repository are not nil before attempting to close them. If an error occurs while closing the publisher, it is stored in firstErr. The function returns firstErr, which will be nil if no errors occurred during the closing of resources.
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
