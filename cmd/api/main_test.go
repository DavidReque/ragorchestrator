package main

import (
	"errors"
	"testing"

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
