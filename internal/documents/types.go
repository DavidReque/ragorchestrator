package documents

import "time"

type listDocumentsResponse struct {
	Documents []documentSummaryResponse `json:"documents"`
}

type documentSummaryResponse struct {
	ID             string         `json:"id"`
	Filename       string         `json:"filename"`
	ContentType    string         `json:"content_type"`
	Status         string         `json:"status"`
	PipelineStatus string         `json:"pipeline_status"`
	Metadata       map[string]any `json:"metadata"`
	ErrorMessage   *string        `json:"error_message"`
	CreatedAt      string         `json:"created_at"`
	UpdatedAt      string         `json:"updated_at"`
}

type documentDetailResponse struct {
	ID             string                 `json:"id"`
	Filename       string                 `json:"filename"`
	ContentType    string                 `json:"content_type"`
	SizeBytes      int64                  `json:"size_bytes"`
	ChecksumSHA256 string                 `json:"checksum_sha256"`
	Status         string                 `json:"status"`
	PipelineStatus string                 `json:"pipeline_status"`
	Metadata       map[string]any         `json:"metadata"`
	PageCount      int                    `json:"page_count"`
	ChunkCount     int                    `json:"chunk_count"`
	EmbeddingCount int                    `json:"embedding_count"`
	ParserVersion  *string                `json:"parser_version"`
	ErrorMessage   *string                `json:"error_message"`
	CreatedAt      string                 `json:"created_at"`
	UpdatedAt      string                 `json:"updated_at"`
	ProcessedAt    *string                `json:"processed_at"`
	Stages         documentStagesResponse `json:"stages"`
}

type updateDocumentMetadataRequest struct {
	Metadata *map[string]any `json:"metadata"`
}

type documentStagesResponse struct {
	Parse taskStageResponse `json:"parse"`
	Chunk taskStageResponse `json:"chunk"`
	Embed taskStageResponse `json:"embed"`
}

type taskStageResponse struct {
	TaskID       *string `json:"task_id"`
	Status       string  `json:"status"`
	Attempts     int     `json:"attempts"`
	ErrorMessage *string `json:"error_message"`
	UpdatedAt    *string `json:"updated_at"`
}

func formatTime(t time.Time) string {
	return t.UTC().Format(time.RFC3339)
}

func formatTimePtr(t *time.Time) *string {
	if t == nil {
		return nil
	}
	s := formatTime(*t)
	return &s
}
