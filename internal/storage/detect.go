package storage

import (
	"archive/zip"
	"bytes"
	"errors"
	"io"
	"mime"
	"os"
	"path/filepath"
	"strings"
	"unicode/utf8"
)

const (
	MIMEApplicationPDF  = "application/pdf"
	MIMEApplicationDOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
	MIMEApplicationXLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
	MIMEApplicationPPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
	MIMETextHTML        = "text/html"
	MIMETextMarkdown    = "text/markdown"
	MIMETextPlain       = "text/plain"

	MaxZIPEntries           = 2000
	MaxZIPUncompressedBytes = uint64(100 * 1024 * 1024)
	MinZIPRatioCheckBytes   = uint64(10 * 1024 * 1024)
	MaxZIPCompressionRatio  = uint64(100)

	sniffHeaderBytes = 512
	textReadBufBytes = 32 * 1024
)

var utf8BOM = []byte{0xEF, 0xBB, 0xBF}

type detectedDocument struct {
	mime string
	ext  string
}

func detectDocumentType(file *os.File, size int64, header []byte, originalFilename, declaredContentType string) (detectedDocument, error) {
	ext := strings.ToLower(filepath.Ext(originalFilename))
	declaredMIME := parseDeclaredMIME(declaredContentType)

	// 1. PDF signature takes precedence over filename and declared MIME.
	if len(header) >= 5 && string(header[:5]) == "%PDF-" {
		return detectedDocument{mime: MIMEApplicationPDF, ext: ".pdf"}, nil
	}

	// 2. ZIP signatures are inspected as OOXML archives with zip-bomb caps.
	if hasZIPSignature(header) {
		return detectOOXMLDocument(file, size, ext, declaredMIME)
	}

	// 3. Never downgrade a broken binary document claimed by extension or MIME to text/plain.
	if isBinaryDocumentHint(ext, declaredMIME) {
		return detectedDocument{}, ErrInvalidFile
	}

	// 4. Select text format candidate and validate full file as UTF-8 text without control bytes.
	candidate, ok := selectTextCandidate(ext, declaredMIME, header)
	if !ok {
		return detectedDocument{}, ErrUnsupportedMediaType
	}
	if err := validateUTF8TextFile(file); err != nil {
		return detectedDocument{}, err
	}
	return candidate, nil
}

func parseDeclaredMIME(raw string) string {
	mediaType, _, err := mime.ParseMediaType(raw)
	if err == nil {
		return strings.ToLower(strings.TrimSpace(mediaType))
	}
	head, _, _ := strings.Cut(raw, ";")
	return strings.ToLower(strings.TrimSpace(head))
}

func hasZIPSignature(header []byte) bool {
	if len(header) < 4 {
		return false
	}
	sig := string(header[:4])
	return sig == "PK\x03\x04" || sig == "PK\x05\x06" || sig == "PK\x07\x08"
}

func detectOOXMLDocument(file *os.File, size int64, ext, declaredMIME string) (detectedDocument, error) {
	zr, err := zip.NewReader(file, size)
	if err != nil {
		return detectedDocument{}, ErrInvalidFile
	}
	if len(zr.File) > MaxZIPEntries {
		return detectedDocument{}, ErrInvalidFile
	}

	var totalUncompressed uint64
	var hasContentTypes, hasWord, hasExcel, hasPPT bool
	for _, f := range zr.File {
		if f.UncompressedSize64 > MaxZIPUncompressedBytes-totalUncompressed {
			return detectedDocument{}, ErrInvalidFile
		}
		totalUncompressed += f.UncompressedSize64

		switch f.Name {
		case "[Content_Types].xml":
			hasContentTypes = true
		case "word/document.xml":
			hasWord = true
		case "xl/workbook.xml":
			hasExcel = true
		case "ppt/presentation.xml":
			hasPPT = true
		}
	}
	// Compare against actual archive size on disk so forged central-directory compressed sizes cannot bypass the cap.
	if totalUncompressed > MinZIPRatioCheckBytes && (totalUncompressed-1)/MaxZIPCompressionRatio >= uint64(size) {
		return detectedDocument{}, ErrInvalidFile
	}

	matches := 0
	if hasWord {
		matches++
	}
	if hasExcel {
		matches++
	}
	if hasPPT {
		matches++
	}
	if matches > 1 {
		return detectedDocument{}, ErrInvalidFile
	}
	if hasContentTypes && matches == 1 {
		switch {
		case hasWord:
			return detectedDocument{mime: MIMEApplicationDOCX, ext: ".docx"}, nil
		case hasExcel:
			return detectedDocument{mime: MIMEApplicationXLSX, ext: ".xlsx"}, nil
		case hasPPT:
			return detectedDocument{mime: MIMEApplicationPPTX, ext: ".pptx"}, nil
		}
	}
	if isBinaryDocumentHint(ext, declaredMIME) {
		return detectedDocument{}, ErrInvalidFile
	}
	return detectedDocument{}, ErrUnsupportedMediaType
}

func isBinaryDocumentHint(ext, declaredMIME string) bool {
	switch ext {
	case ".pdf", ".docx", ".xlsx", ".pptx":
		return true
	}
	switch declaredMIME {
	case MIMEApplicationPDF, MIMEApplicationDOCX, MIMEApplicationXLSX, MIMEApplicationPPTX:
		return true
	}
	return false
}

func selectTextCandidate(ext, declaredMIME string, header []byte) (detectedDocument, bool) {
	switch ext {
	case ".html", ".htm":
		return detectedDocument{mime: MIMETextHTML, ext: ".html"}, true
	case ".md", ".markdown":
		return detectedDocument{mime: MIMETextMarkdown, ext: ".md"}, true
	case ".txt":
		return detectedDocument{mime: MIMETextPlain, ext: ".txt"}, true
	case "":
		switch declaredMIME {
		case MIMETextHTML:
			return detectedDocument{mime: MIMETextHTML, ext: ".html"}, true
		case MIMETextMarkdown:
			return detectedDocument{mime: MIMETextMarkdown, ext: ".md"}, true
		case MIMETextPlain:
			return detectedDocument{mime: MIMETextPlain, ext: ".txt"}, true
		case "", "application/octet-stream":
			if looksLikeHTML(header) {
				return detectedDocument{mime: MIMETextHTML, ext: ".html"}, true
			}
		}
	}
	return detectedDocument{}, false
}

func looksLikeHTML(header []byte) bool {
	trimmed := bytes.TrimSpace(bytes.TrimPrefix(header, utf8BOM))
	prefix := strings.ToLower(string(trimmed[:min(len(trimmed), 64)]))
	return strings.HasPrefix(prefix, "<!doctype html") ||
		strings.HasPrefix(prefix, "<html") ||
		strings.HasPrefix(prefix, "<head") ||
		strings.HasPrefix(prefix, "<body")
}

func validateUTF8TextFile(file *os.File) error {
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		return err
	}
	buf := make([]byte, textReadBufBytes)
	var carry []byte
	checkedBOM := false

	for {
		n, readErr := file.Read(buf)
		eof := errors.Is(readErr, io.EOF)
		if readErr != nil && !eof {
			return readErr
		}
		data := buf[:n]
		if len(carry) > 0 {
			data = append(carry, data...)
		}
		if !checkedBOM {
			if len(data) < len(utf8BOM) && !eof {
				carry = append(carry[:0], data...)
				continue
			}
			data = bytes.TrimPrefix(data, utf8BOM)
			checkedBOM = true
		}
		for len(data) > 0 {
			if !utf8.FullRune(data) {
				if eof {
					return ErrInvalidFile
				}
				break
			}
			r, width := utf8.DecodeRune(data)
			if r == utf8.RuneError && width == 1 {
				return ErrInvalidFile
			}
			if r == 0 || (r < 0x20 && r != '\t' && r != '\n' && r != '\r' && r != '\f') {
				return ErrInvalidFile
			}
			data = data[width:]
		}
		if eof {
			return nil
		}
		carry = append(carry[:0], data...)
	}
}
