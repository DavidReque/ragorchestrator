package main

import (
	"context"
	"errors"
	"net/http"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

type recordingPublisher struct {
	events *[]string
	err    error
}

func (p recordingPublisher) Close() error {
	*p.events = append(*p.events, "publisher")
	return p.err
}

type recordingRepository struct {
	events *[]string
}

func (r recordingRepository) Close() {
	*r.events = append(*r.events, "repository")
}

func TestCloseResourcesClosesPublisherBeforeRepository(t *testing.T) {
	events := []string{}
	publisherErr := errors.New("publisher close failed")

	err := closeResources(recordingPublisher{events: &events, err: publisherErr}, recordingRepository{events: &events})

	require.Equal(t, []string{"publisher", "repository"}, events)
	require.ErrorIs(t, err, publisherErr)
}

type fakeDispatcher struct {
	events *[]string
	err    error
}

func (d fakeDispatcher) Run(ctx context.Context) error {
	<-ctx.Done()
	*d.events = append(*d.events, "dispatcher")
	return d.err
}

func TestAwaitDispatcherAndCloseResourcesWaitsForDispatcherBeforeClosing(t *testing.T) {
	events := []string{}
	publisherErr := errors.New("publisher close failed")

	dispatcherCtx, cancel := context.WithCancel(context.Background())
	defer cancel()
	errCh := make(chan error, 1)
	go func() {
		errCh <- fakeDispatcher{events: &events}.Run(dispatcherCtx)
	}()

	cancel()
	err := awaitDispatcherAndCloseResources(
		errCh,
		cancel,
		recordingPublisher{events: &events, err: publisherErr},
		recordingRepository{events: &events},
	)

	require.Equal(t, []string{"dispatcher", "publisher", "repository"}, events)
	require.ErrorIs(t, err, publisherErr)
}

func TestAwaitDispatcherAndCloseResourcesReturnsDispatcherError(t *testing.T) {
	events := []string{}
	dispatcherErr := errors.New("dispatcher failed")

	dispatcherCtx, cancel := context.WithCancel(context.Background())
	defer cancel()
	errCh := make(chan error, 1)
	go func() {
		errCh <- fakeDispatcher{events: &events, err: dispatcherErr}.Run(dispatcherCtx)
	}()

	cancel()
	err := awaitDispatcherAndCloseResources(
		errCh,
		cancel,
		recordingPublisher{events: &events},
		recordingRepository{events: &events},
	)

	require.ErrorIs(t, err, dispatcherErr)
	require.Equal(t, []string{"dispatcher", "publisher", "repository"}, events)
}

func TestAwaitDispatcherAndCloseResourcesWithoutDispatcherClosesResources(t *testing.T) {
	events := []string{}

	err := awaitDispatcherAndCloseResources(
		nil,
		nil,
		recordingPublisher{events: &events},
		recordingRepository{events: &events},
	)

	require.NoError(t, err)
	require.Equal(t, []string{"publisher", "repository"}, events)
}

func TestNewHTTPServerSetsReadHeaderAndIdleTimeouts(t *testing.T) {
	handler := http.NewServeMux()
	server := newHTTPServer(":8080", handler)

	require.Equal(t, ":8080", server.Addr)
	require.Same(t, handler, server.Handler)
	require.Equal(t, 10*time.Second, server.ReadHeaderTimeout)
	require.Equal(t, 120*time.Second, server.IdleTimeout)
	require.Equal(t, time.Duration(0), server.WriteTimeout)
}
