package storage

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"math"
	"os"
	"path/filepath"

	"github.com/google/uuid"
)

var (
	ErrInvalidFile          = errors.New("invalid file")
	ErrUnsupportedMediaType = errors.New("unsupported media type")
	ErrSizeExceeded         = errors.New("file exceeds maximum size")
)

type StoredFile struct {
	Path           string
	SizeBytes      int64
	ChecksumSHA256 string
	ContentType    string
}

type Storage interface {
	SaveDocument(ctx context.Context, src io.Reader, originalFilename, contentType string, maxBytes int64) (StoredFile, error)
	Delete(ctx context.Context, path string) error
}

type localStorage struct {
	uploadDir string
}

var _ Storage = (*localStorage)(nil)

func NewLocalStorage(uploadDir string) Storage {
	return &localStorage{uploadDir: uploadDir}
}

type headerCapture struct {
	buf []byte
}

func (h *headerCapture) Write(p []byte) (int, error) {
	if rem := sniffHeaderBytes - len(h.buf); rem > 0 {
		h.buf = append(h.buf, p[:min(len(p), rem)]...)
	}
	return len(p), nil
}

func (s *localStorage) SaveDocument(ctx context.Context, src io.Reader, originalFilename, contentType string, maxBytes int64) (StoredFile, error) {
	if err := ctx.Err(); err != nil {
		return StoredFile{}, err
	}
	if maxBytes <= 0 {
		return StoredFile{}, ErrSizeExceeded
	}

	tmp, err := os.CreateTemp(s.uploadDir, ".upload-*")
	if err != nil {
		return StoredFile{}, err
	}
	tempName := tmp.Name()
	committed := false
	// Ensure that the temporary file is closed and removed if not committed
	defer func() {
		_ = tmp.Close()
		if !committed {
			_ = os.Remove(tempName)
		}
	}()

	hash := sha256.New()
	var header headerCapture
	writer := io.MultiWriter(tmp, hash, &header)
	limit := maxBytes + 1
	probeForOverflow := maxBytes == math.MaxInt64
	if probeForOverflow {
		limit = maxBytes
	}
	limited := &io.LimitedReader{R: src, N: limit}

	size, err := io.Copy(writer, limited)
	if err != nil {
		return StoredFile{}, err
	}
	overflow, err := checkStreamOverflow(src, limited, probeForOverflow)
	if err != nil {
		return StoredFile{}, err
	}
	if overflow {
		return StoredFile{}, ErrSizeExceeded
	}
	if size == 0 {
		return StoredFile{}, ErrInvalidFile
	}
	if err := ctx.Err(); err != nil {
		return StoredFile{}, err
	}

	detected, err := detectDocumentType(tmp, size, header.buf, originalFilename, contentType)
	if err != nil {
		return StoredFile{}, err
	}
	if err := tmp.Sync(); err != nil {
		return StoredFile{}, err
	}
	if err := tmp.Close(); err != nil {
		return StoredFile{}, err
	}

	finalPath := filepath.Join(s.uploadDir, uuid.New().String()+detected.ext)
	if err := os.Rename(tempName, finalPath); err != nil {
		return StoredFile{}, err
	}
	committed = true
	return StoredFile{
		Path:           finalPath,
		SizeBytes:      size,
		ChecksumSHA256: hex.EncodeToString(hash.Sum(nil)),
		ContentType:    detected.mime,
	}, nil
}

func checkStreamOverflow(src io.Reader, limited *io.LimitedReader, probeForOverflow bool) (bool, error) {
	if limited.N != 0 {
		return false, nil
	}
	if !probeForOverflow {
		return true, nil
	}

	var extra [1]byte
	probe := &io.LimitedReader{R: src, N: 1}
	n, err := io.ReadFull(probe, extra[:])
	if n > 0 {
		return true, nil
	}
	if !errors.Is(err, io.EOF) && !errors.Is(err, io.ErrUnexpectedEOF) {
		return false, err
	}
	return false, nil
}

func (s *localStorage) Delete(ctx context.Context, path string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	return os.Remove(path)
}
