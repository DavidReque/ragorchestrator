package storage

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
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

func buildSyntheticZIP(t *testing.T, files map[string][]byte) []byte {
	t.Helper()

	var buf bytes.Buffer
	zw := zip.NewWriter(&buf)
	for name, body := range files {
		w, err := zw.Create(name)
		require.NoError(t, err)
		_, err = w.Write(body)
		require.NoError(t, err)
	}
	require.NoError(t, zw.Close())
	return buf.Bytes()
}

func TestSaveDocumentStoresValidFormatsByUUIDPath(t *testing.T) {
	cases := []struct {
		name     string
		filename string
		declared string
		content  []byte
		wantMIME string
		wantExt  string
	}{
		{
			name:     "pdf ignores traversal and spoofed mime",
			filename: `..\..\unsafe.pdf`,
			declared: "text/plain",
			content:  []byte("%PDF-1.7\nbody"),
			wantMIME: MIMEApplicationPDF,
			wantExt:  ".pdf",
		},
		{
			name:     "docx detected by ooxml manifest",
			filename: "../../report.pdf",
			declared: "text/plain",
			content: buildSyntheticZIP(t, map[string][]byte{
				"[Content_Types].xml": []byte(`<Types/>`),
				"word/document.xml":   []byte(`<w:document/>`),
			}),
			wantMIME: MIMEApplicationDOCX,
			wantExt:  ".docx",
		},
		{
			name:     "xlsx detected by ooxml manifest",
			filename: "sheet.bin",
			declared: "application/octet-stream",
			content: buildSyntheticZIP(t, map[string][]byte{
				"[Content_Types].xml": []byte(`<Types/>`),
				"xl/workbook.xml":     []byte(`<workbook/>`),
			}),
			wantMIME: MIMEApplicationXLSX,
			wantExt:  ".xlsx",
		},
		{
			name:     "pptx detected by ooxml manifest",
			filename: "deck.txt",
			declared: "text/plain",
			content: buildSyntheticZIP(t, map[string][]byte{
				"[Content_Types].xml":  []byte(`<Types/>`),
				"ppt/presentation.xml": []byte(`<p:presentation/>`),
			}),
			wantMIME: MIMEApplicationPPTX,
			wantExt:  ".pptx",
		},
		{
			name:     "html normalized to canonical ext and mime",
			filename: "page.HTM",
			declared: "application/octet-stream",
			content:  []byte("<!DOCTYPE html><html><body>hello</body></html>"),
			wantMIME: MIMETextHTML,
			wantExt:  ".html",
		},
		{
			name:     "markdown normalized to canonical ext and mime",
			filename: "readme.markdown",
			declared: "text/plain",
			content:  []byte("# Title\n\nParagraph\n"),
			wantMIME: MIMETextMarkdown,
			wantExt:  ".md",
		},
		{
			name:     "plain text with utf8 bom",
			filename: "notes.txt",
			declared: "application/octet-stream",
			content:  append([]byte{0xEF, 0xBB, 0xBF}, []byte("hola mundo\tline 2\r\n")...),
			wantMIME: MIMETextPlain,
			wantExt:  ".txt",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			s := NewLocalStorage(dir)

			result, err := s.SaveDocument(context.Background(), bytes.NewReader(tc.content), tc.filename, tc.declared, 25*1024*1024)
			require.NoError(t, err)
			require.Equal(t, tc.wantMIME, result.ContentType)
			require.Equal(t, int64(len(tc.content)), result.SizeBytes)
			require.Equal(t, sha256Hex(tc.content), result.ChecksumSHA256)
			require.FileExists(t, result.Path)
			require.True(t, strings.HasPrefix(filepath.Clean(result.Path), filepath.Clean(dir)+string(os.PathSeparator)))
			require.NotContains(t, result.Path, "unsafe.pdf")

			persisted, err := os.ReadFile(result.Path)
			require.NoError(t, err)
			require.Equal(t, tc.content, persisted)

			basename := filepath.Base(result.Path)
			require.Equal(t, tc.wantExt, filepath.Ext(basename))
			parsedUUID, err := uuid.Parse(strings.TrimSuffix(basename, tc.wantExt))
			require.NoError(t, err)
			require.Equal(t, parsedUUID.String()+tc.wantExt, basename)

			entries := directoryEntries(t, dir)
			require.Len(t, entries, 1)
			require.Equal(t, basename, entries[0].Name())
		})
	}
}

func TestSaveDocumentRejectsEmptyInput(t *testing.T) {
	dir := t.TempDir()
	s := NewLocalStorage(dir)

	_, err := s.SaveDocument(context.Background(), bytes.NewReader(nil), "empty.pdf", MIMEApplicationPDF, 25*1024*1024)
	require.ErrorIs(t, err, ErrInvalidFile)
	require.Empty(t, directoryEntries(t, dir))
}

func TestSaveDocumentRejectsContentOverByteLimitAndCleansUp(t *testing.T) {
	dir := t.TempDir()
	s := NewLocalStorage(dir)
	content := []byte("%PDF-1.7\nbody")

	_, err := s.SaveDocument(context.Background(), bytes.NewReader(content), "large.pdf", MIMEApplicationPDF, int64(len(content)-1))
	require.ErrorIs(t, err, ErrSizeExceeded)
	require.Empty(t, directoryEntries(t, dir))
}

func TestSaveDocumentRejectsCorruptedBinaryClaimedAsText(t *testing.T) {
	cases := []struct {
		name     string
		filename string
		declared string
		content  []byte
	}{
		{name: "pdf ext with plain text", filename: "file.pdf", declared: MIMETextPlain, content: []byte("hello")},
		{name: "pdf ext with truncated header", filename: "file.pdf", declared: MIMEApplicationPDF, content: []byte("%PD")},
		{name: "docx ext with plain text", filename: "file.docx", declared: MIMETextPlain, content: []byte("hello")},
		{name: "xlsx ext with plain text", filename: "file.xlsx", declared: MIMETextPlain, content: []byte("hello")},
		{name: "pptx ext with plain text", filename: "file.pptx", declared: MIMETextPlain, content: []byte("hello")},
		{name: "declared pdf mime on txt", filename: "notes.txt", declared: MIMEApplicationPDF, content: []byte("hello")},
		{name: "declared docx mime on extensionless", filename: "doc", declared: MIMEApplicationDOCX, content: []byte("hello")},
		{name: "declared xlsx mime on extensionless", filename: "sheet", declared: MIMEApplicationXLSX, content: []byte("hello")},
		{name: "declared pptx mime on extensionless", filename: "slides", declared: MIMEApplicationPPTX, content: []byte("hello")},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			s := NewLocalStorage(dir)

			_, err := s.SaveDocument(context.Background(), bytes.NewReader(tc.content), tc.filename, tc.declared, 1024)
			require.ErrorIs(t, err, ErrInvalidFile)
			require.Empty(t, directoryEntries(t, dir))
		})
	}
}

func TestSaveDocumentRejectsUnsupportedMediaTypes(t *testing.T) {
	genericZIP := buildSyntheticZIP(t, map[string][]byte{
		"hello.txt": []byte("just a zip"),
	})
	pngBytes := []byte{0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n', 0x00, 0x00}

	cases := []struct {
		name     string
		filename string
		declared string
		content  []byte
	}{
		{name: "generic zip", filename: "archive.zip", declared: "application/zip", content: genericZIP},
		{name: "png image", filename: "image.png", declared: "image/png", content: pngBytes},
		{name: "legacy doc", filename: "legacy.doc", declared: "application/msword", content: []byte("legacy binary")},
		{name: "json file", filename: "data.json", declared: "application/json", content: []byte(`{"a":1}`)},
		{name: "csv file", filename: "rows.csv", declared: "text/csv", content: []byte("a,b\n1,2\n")},
		{name: "extensionless unknown binary", filename: "blob", declared: "application/octet-stream", content: []byte{0x89, 0x50, 0x4e, 0x47, 0x00, 0x01}},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			s := NewLocalStorage(dir)

			_, err := s.SaveDocument(context.Background(), bytes.NewReader(tc.content), tc.filename, tc.declared, 1024*1024)
			require.ErrorIs(t, err, ErrUnsupportedMediaType)
			require.Empty(t, directoryEntries(t, dir))
		})
	}
}

func TestSaveDocumentRejectsCorruptZIPAndAmbiguousOOXML(t *testing.T) {
	cases := []struct {
		name     string
		filename string
		declared string
		content  []byte
	}{
		{
			name:     "truncated zip signature",
			filename: "broken.docx",
			declared: MIMEApplicationDOCX,
			content:  []byte("PK\x03\x04bad"),
		},
		{
			name:     "ambiguous docx and xlsx markers",
			filename: "ambiguous.docx",
			declared: MIMEApplicationDOCX,
			content: buildSyntheticZIP(t, map[string][]byte{
				"[Content_Types].xml": []byte(`<Types/>`),
				"word/document.xml":   []byte(`<w:document/>`),
				"xl/workbook.xml":     []byte(`<workbook/>`),
			}),
		},
		{
			name:     "non-ooxml zip named fake.docx",
			filename: "fake.docx",
			declared: "application/zip",
			content: buildSyntheticZIP(t, map[string][]byte{
				"readme.txt": []byte("not office"),
			}),
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			s := NewLocalStorage(dir)

			_, err := s.SaveDocument(context.Background(), bytes.NewReader(tc.content), tc.filename, tc.declared, 1024*1024)
			require.ErrorIs(t, err, ErrInvalidFile)
			require.Empty(t, directoryEntries(t, dir))
		})
	}
}

func TestSaveDocumentAllowsSmallHighRatioOOXMLAndRejectsLargeZipBomb(t *testing.T) {
	t.Run("small high ratio docx succeeds", func(t *testing.T) {
		dir := t.TempDir()
		s := NewLocalStorage(dir)
		content := buildSyntheticZIP(t, map[string][]byte{
			"[Content_Types].xml": []byte(`<Types/>`),
			"word/document.xml":   []byte("<w:document>" + strings.Repeat(" ", 512*1024) + "</w:document>"),
		})
		require.Less(t, len(content), 5*1024)

		result, err := s.SaveDocument(context.Background(), bytes.NewReader(content), "small.docx", MIMEApplicationDOCX, 1024*1024)
		require.NoError(t, err)
		require.Equal(t, MIMEApplicationDOCX, result.ContentType)
		require.Equal(t, ".docx", filepath.Ext(result.Path))
	})

	t.Run("zip with more than 2000 entries rejected", func(t *testing.T) {
		dir := t.TempDir()
		s := NewLocalStorage(dir)
		files := map[string][]byte{
			"[Content_Types].xml": []byte(`<Types/>`),
			"word/document.xml":   []byte(`<w:document/>`),
		}
		for i := range 2000 {
			files[fmt.Sprintf("extra/f%d.xml", i)] = []byte(`<x/>`)
		}
		content := buildSyntheticZIP(t, files)

		_, err := s.SaveDocument(context.Background(), bytes.NewReader(content), "many.docx", MIMEApplicationDOCX, 25*1024*1024)
		require.ErrorIs(t, err, ErrInvalidFile)
		require.Empty(t, directoryEntries(t, dir))
	})

	t.Run("large high ratio zip bomb rejected", func(t *testing.T) {
		dir := t.TempDir()
		s := NewLocalStorage(dir)
		content := buildSyntheticZIP(t, map[string][]byte{
			"[Content_Types].xml": []byte(`<Types/>`),
			"word/document.xml":   bytes.Repeat([]byte{0}, 12*1024*1024),
		})
		require.Less(t, len(content), 64*1024)

		_, err := s.SaveDocument(context.Background(), bytes.NewReader(content), "bomb.docx", MIMEApplicationDOCX, 25*1024*1024)
		require.ErrorIs(t, err, ErrInvalidFile)
		require.Empty(t, directoryEntries(t, dir))
	})
}

func TestSaveDocumentRejectsInvalidUTF8AndNULInTextFormats(t *testing.T) {
	cases := []struct {
		name     string
		filename string
		content  []byte
	}{
		{name: "invalid utf8 in txt", filename: "bad.txt", content: []byte{0xff, 0xfe, 'a'}},
		{name: "nul byte in txt", filename: "nul.txt", content: []byte("abc\x00def")},
		{name: "invalid utf8 in md", filename: "bad.md", content: []byte("# ok\n\x80\x81")},
		{name: "nul byte in md", filename: "nul.md", content: []byte("# ok\x00")},
		{name: "invalid utf8 in html", filename: "bad.html", content: []byte("<p>\xc3</p>")},
		{name: "nul byte in html", filename: "nul.html", content: []byte("<p>\x00</p>")},
		{name: "control byte in txt", filename: "ctrl.txt", content: []byte("ok\x07bell")},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			s := NewLocalStorage(dir)

			_, err := s.SaveDocument(context.Background(), bytes.NewReader(tc.content), tc.filename, "text/plain", 1024*1024)
			require.ErrorIs(t, err, ErrInvalidFile)
			require.Empty(t, directoryEntries(t, dir))
		})
	}
}

func TestSaveDocumentHandlesExtensionlessTextByDeclaredMIMEOrHTMLSniff(t *testing.T) {
	t.Run("declared text/plain with charset", func(t *testing.T) {
		dir := t.TempDir()
		s := NewLocalStorage(dir)

		result, err := s.SaveDocument(context.Background(), bytes.NewReader([]byte("plain notes")), "notes", "text/plain; charset=utf-8", 1024)
		require.NoError(t, err)
		require.Equal(t, MIMETextPlain, result.ContentType)
		require.Equal(t, ".txt", filepath.Ext(result.Path))
	})

	t.Run("octet-stream sniffed as html", func(t *testing.T) {
		dir := t.TempDir()
		s := NewLocalStorage(dir)

		result, err := s.SaveDocument(context.Background(), bytes.NewReader([]byte("<!DOCTYPE html><html><body>hi</body></html>")), "page", "application/octet-stream", 1024)
		require.NoError(t, err)
		require.Equal(t, MIMETextHTML, result.ContentType)
		require.Equal(t, ".html", filepath.Ext(result.Path))
	})

	t.Run("octet-stream non-html rejected as unsupported", func(t *testing.T) {
		dir := t.TempDir()
		s := NewLocalStorage(dir)

		_, err := s.SaveDocument(context.Background(), bytes.NewReader([]byte("plain bytes")), "plain", "application/octet-stream", 1024)
		require.ErrorIs(t, err, ErrUnsupportedMediaType)
		require.Empty(t, directoryEntries(t, dir))
	})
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

func TestSaveDocumentPropagatesReaderIOError(t *testing.T) {
	dir := t.TempDir()
	s := NewLocalStorage(dir)
	readErr := errors.New("stream reset")
	reader := &errAfterBytesReader{data: []byte("%P"), err: readErr}

	_, err := s.SaveDocument(context.Background(), reader, "broken.pdf", MIMEApplicationPDF, 1024)
	require.ErrorIs(t, err, readErr)
	require.NotErrorIs(t, err, ErrInvalidFile)
	require.NotErrorIs(t, err, ErrUnsupportedMediaType)
	require.Empty(t, directoryEntries(t, dir))
}

func TestDeleteRemovesStoredFileOnly(t *testing.T) {
	dir := t.TempDir()
	s := NewLocalStorage(dir)
	unrelated := filepath.Join(dir, "keep.txt")
	require.NoError(t, os.WriteFile(unrelated, []byte("keep"), 0600))

	result, err := s.SaveDocument(context.Background(), bytes.NewReader([]byte("%PDF-1.7\nbody")), `..\..\unsafe.pdf`, "text/plain", 25*1024*1024)
	require.NoError(t, err)
	require.NoError(t, s.Delete(context.Background(), result.Path))
	require.NoFileExists(t, result.Path)
	require.FileExists(t, unrelated)
	require.Error(t, s.Delete(context.Background(), result.Path))
}
