package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"ragorchestrator/internal/config"
	"ragorchestrator/internal/document"
	httpapi "ragorchestrator/internal/http"
	"ragorchestrator/internal/queue"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"
)

// publisherCloser is an interface that defines a Close method for closing a publisher resource. It is used to ensure that the publisher can be properly closed when it is no longer needed, allowing for resource cleanup and preventing potential memory leaks or other issues related to open connections.
type publisherCloser interface {
	Close() error
}

type repositoryCloser interface {
	Close()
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
	// We use a deferred function to ensure that resources are closed properly, even if an error occurs during the execution of the run function. The deferred function checks if there was an error during the execution of the run function (runErr) and attempts to close the publisher and repository resources. If closing the resources results in an error and there was no previous error (runErr is nil), it sets runErr to the error from closing the resources. This ensures that any errors encountered while closing resources are reported back to the caller of the run function.
	defer func() {
		if err := closeResources(publisherResource, repo); runErr == nil {
			runErr = err
		}
	}()

	publisher, err := queue.NewRabbitPublisher(
		context.Background(),
		cfg.RabbitMQURL,
		cfg.RabbitMQExchange,
		cfg.RabbitMQQueue,
		cfg.RabbitMQKey,
	)
	if err != nil {
		return fmt.Errorf("create publisher: %w", err)
	}
	publisherResource, ok := publisher.(publisherCloser)
	if !ok {
		return errors.New("publisher does not support close")
	}

	fileStorage := storage.NewLocalStorage(cfg.UploadDir)
	service := document.NewService(repo, fileStorage, publisher, nil)
	handler := httpapi.NewHandler(service, repo, publisher)
	server := &http.Server{
		Addr:    cfg.HTTPAddr,
		Handler: handler,
	}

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
