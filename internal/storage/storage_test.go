package storage

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
)

func directoryEntries(t *testing.T, dir string) []os.DirEntry {
	t.Helper()

	entries, err := os.ReadDir(dir)
	require.NoError(t, err)
	return entries
}

func sha256Hex(content []byte) string {
	sum := sha256.Sum256(content)
	return hex.EncodeToString(sum[:])
}

func TestSavePDFStoresValidPDFByUUIDPath(t *testing.T) {
	dir := t.TempDir()
	storage := NewLocalStorage(dir)
	content := []byte("%PDF-1.7\nbody")

	result, err := storage.SavePDF(context.Background(), bytes.NewReader(content), "../../unsafe.pdf", "application/pdf", 25*1024*1024)
	require.NoError(t, err)
	require.NotContains(t, result.Path, "unsafe.pdf")
	require.FileExists(t, result.Path)
	persisted, err := os.ReadFile(result.Path)
	require.NoError(t, err)
	require.Equal(t, content, persisted)
	require.Equal(t, int64(13), result.SizeBytes)
	require.Equal(t, sha256Hex(content), result.ChecksumSHA256)
	basename := filepath.Base(result.Path)
	uuidPart := strings.TrimSuffix(basename, ".pdf")
	parsedUUID, err := uuid.Parse(uuidPart)
	require.NoError(t, err)
	require.Equal(t, parsedUUID.String()+".pdf", basename)
	entries := directoryEntries(t, dir)
	require.Len(t, entries, 1)
	require.Equal(t, basename, entries[0].Name())
	require.Equal(t, ".pdf", filepath.Ext(entries[0].Name()))
}

func TestSavePDFRejectsNonPDFSignature(t *testing.T) {
	dir := t.TempDir()
	storage := NewLocalStorage(dir)

	_, err := storage.SavePDF(context.Background(), bytes.NewReader([]byte("hello")), "file.pdf", "application/pdf", 25*1024*1024)
	require.ErrorIs(t, err, ErrInvalidPDF)
	require.Empty(t, directoryEntries(t, dir))
}

func TestSavePDFRejectsEmptyInput(t *testing.T) {
	dir := t.TempDir()
	storage := NewLocalStorage(dir)

	_, err := storage.SavePDF(context.Background(), bytes.NewReader(nil), "empty.pdf", "application/pdf", 25*1024*1024)
	require.ErrorIs(t, err, ErrInvalidPDF)
	require.Empty(t, directoryEntries(t, dir))
}

func TestSavePDFRejectsContentOverByteLimitAndCleansUp(t *testing.T) {
	dir := t.TempDir()
	storage := NewLocalStorage(dir)
	content := []byte("%PDF-1.7\nbody")

	_, err := storage.SavePDF(context.Background(), bytes.NewReader(content), "large.pdf", "application/pdf", int64(len(content)-1))
	require.ErrorIs(t, err, ErrSizeExceeded)
	require.Empty(t, directoryEntries(t, dir))
}

func TestSavePDFIgnoresTraversalFilenameAndDeleteRemovesStoredFile(t *testing.T) {
	dir := t.TempDir()
	storage := NewLocalStorage(dir)
	content := []byte("%PDF-1.7\nbody")
	unrelated := filepath.Join(dir, "keep.txt")
	require.NoError(t, os.WriteFile(unrelated, []byte("keep"), 0600))

	result, err := storage.SavePDF(context.Background(), bytes.NewReader(content), `..\..\unsafe.pdf`, "text/plain", 25*1024*1024)
	require.NoError(t, err)
	require.NotContains(t, result.Path, "unsafe.pdf")
	require.True(t, strings.HasPrefix(filepath.Clean(result.Path), filepath.Clean(dir)+string(os.PathSeparator)))
	require.NoError(t, storage.Delete(context.Background(), result.Path))
	require.NoFileExists(t, result.Path)
	require.FileExists(t, unrelated)
	require.Error(t, storage.Delete(context.Background(), result.Path))
}

type errAfterBytesReader struct {
	data []byte
	err  error
	read bool
}

func (r *errAfterBytesReader) Read(p []byte) (int, error) {
	if r.read {
		return 0, r.err
	}
	r.read = true
	n := copy(p, r.data)
	return n, r.err
}

func TestSavePDFPropagatesReaderIOErrorDuringHeaderRead(t *testing.T) {
	dir := t.TempDir()
	storage := NewLocalStorage(dir)
	readErr := errors.New("stream reset")
	reader := &errAfterBytesReader{data: []byte("%P"), err: readErr}

	_, err := storage.SavePDF(context.Background(), reader, "broken.pdf", "application/pdf", 1024)
	require.ErrorIs(t, err, readErr)
	require.NotErrorIs(t, err, ErrInvalidPDF)
	require.Empty(t, directoryEntries(t, dir))
}

func TestSavePDFRejectsTruncatedHeaderWithInvalidPDF(t *testing.T) {
	dir := t.TempDir()
	storage := NewLocalStorage(dir)

	_, err := storage.SavePDF(context.Background(), bytes.NewReader([]byte("%PD")), "short.pdf", "application/pdf", 1024)
	require.ErrorIs(t, err, ErrInvalidPDF)
	require.Empty(t, directoryEntries(t, dir))
}
