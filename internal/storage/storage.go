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
	ErrInvalidPDF   = errors.New("invalid PDF")
	ErrSizeExceeded = errors.New("PDF exceeds maximum size")
)

type StoredFile struct {
	Path           string
	SizeBytes      int64
	ChecksumSHA256 string
}

type Storage interface {
	SavePDF(ctx context.Context, src io.Reader, originalFilename, contentType string, maxBytes int64) (StoredFile, error)
	Delete(ctx context.Context, path string) error
}

type localStorage struct {
	uploadDir string
}

var _ Storage = (*localStorage)(nil)

func NewLocalStorage(uploadDir string) Storage {
	return &localStorage{uploadDir: uploadDir}
}

func (s *localStorage) SavePDF(ctx context.Context, src io.Reader, originalFilename, contentType string, maxBytes int64) (StoredFile, error) {
	if err := ctx.Err(); err != nil {
		return StoredFile{}, err
	}
	if maxBytes <= 0 {
		return StoredFile{}, ErrSizeExceeded
	}

	tmp, err := os.CreateTemp(s.uploadDir, ".pdf-*")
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
	writer := io.MultiWriter(tmp, hash)
	limit := maxBytes + 1
	probeForOverflow := maxBytes == math.MaxInt64
	if probeForOverflow {
		limit = maxBytes
	}
	limited := &io.LimitedReader{R: src, N: limit}
	checkOverflow := func() (bool, error) {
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
	// Read the first 5 bytes to check for the PDF header
	prefix := make([]byte, 5)
	prefixCount, readErr := io.ReadFull(limited, prefix) // ReadFull returns io.ErrUnexpectedEOF if fewer than len(prefix) bytes are read
	if prefixCount > 0 {
		if _, writeErr := writer.Write(prefix[:prefixCount]); writeErr != nil {
			return StoredFile{}, writeErr
		}
	}
	// Check for overflow after reading the prefix
	overflow, overflowErr := checkOverflow()
	if overflowErr != nil {
		return StoredFile{}, overflowErr
	}
	if overflow {
		return StoredFile{}, ErrSizeExceeded
	}
	if readErr != nil {
		if errors.Is(readErr, io.EOF) || errors.Is(readErr, io.ErrUnexpectedEOF) {
			return StoredFile{}, ErrInvalidPDF
		}
		return StoredFile{}, readErr
	}
	if string(prefix) != "%PDF-" {
		return StoredFile{}, ErrInvalidPDF
	}

	// Read the rest of the file
	remaining, err := io.Copy(writer, limited)
	if err != nil {
		return StoredFile{}, err
	}
	// Check for overflow after reading the remaining bytes
	size := int64(prefixCount) + remaining
	overflow, err = checkOverflow()
	if err != nil {
		return StoredFile{}, err
	}
	if overflow {
		return StoredFile{}, ErrSizeExceeded
	}
	if err := ctx.Err(); err != nil {
		return StoredFile{}, err
	}

	if err := tmp.Sync(); err != nil {
		return StoredFile{}, err
	}
	if err := tmp.Close(); err != nil {
		return StoredFile{}, err
	}

	finalPath := filepath.Join(s.uploadDir, uuid.New().String()+".pdf")
	if err := os.Rename(tempName, finalPath); err != nil {
		return StoredFile{}, err
	}
	committed = true
	return StoredFile{
		Path:           finalPath,
		SizeBytes:      size,
		ChecksumSHA256: hex.EncodeToString(hash.Sum(nil)),
	}, nil
}

func (s *localStorage) Delete(ctx context.Context, path string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	return os.Remove(path)
}
