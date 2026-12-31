# Search Evaluation

This guide explains how to evaluate retrieval quality across search configurations (`semantic`, `hybrid`, `semantic+rerank`, `hybrid+rerank`) using the built-in evaluation CLI in `services/search/app/evaluation.py`.

## What It Measures

For a given cutoff `k` (default `5`, allowed range `1..50`) and a set of labeled queries:

- **`recall@k`**: Fraction of ground-truth targets for a query that appear in the top `k` results, averaged across all queries.
- **`MRR` (Mean Reciprocal Rank)**: Average of `1 / rank` (1-based) of the first result in the top `k` that matches any ground-truth target for the query (`0.0` if no result in the top `k` matches).

## Dataset Format

The dataset is a UTF-8 JSONL file (blank lines are ignored). Each line is a JSON object with:

- `id`: unique non-empty string identifier for the query.
- `query`: non-empty query string sent to `POST /search`.
- `relevant`: non-empty list of target objects, each with:
  - `filename`: exact document filename (non-empty string).
  - `pages` *(optional)*: non-empty list of 1-based positive integers.

Example:

```jsonl
{"id":"q1","query":"quarterly revenue growth","relevant":[{"filename":"annual-report.pdf","pages":[4,5]}]}
{"id":"q2","query":"data retention policy","relevant":[{"filename":"security-handbook.pdf"}]}
```

### Relevance Rule

A returned chunk matches a target if:

1. `result["filename"] == target.filename`, and
2. If `target.pages` is omitted, any page matches; otherwise at least one page `p` in `target.pages` satisfies `page_start <= p <= page_end`.

## Running the Evaluation

Use a **dedicated evaluation tenant with at most 100 ready documents**, because the CLI validates corpus readiness via `GET /documents?limit=100` before running queries.

If you run a large dataset or multiple configs back-to-back, consider increasing `RATE_LIMIT_SEARCH_PER_MINUTE` (or setting it to `0` to disable the search rate limit) in your test environment. The client automatically retries `429` responses up to 5 times using `Retry-After`.

```bash
cd services/search && python -m app.evaluation \
  --dataset ../../eval/golden.jsonl \
  --api-key "$KEY" \
  --output report.json
```

Useful flags:

- `--base-url`: API base URL (default `http://localhost:8080`).
- `--api-key`: Tenant API key (defaults to `RAG_API_KEY`).
- `--k`: Top-`k` cutoff between `1` and `50` (default `5`).
- `--configs`: Comma-separated list of configs (default `semantic,hybrid,semantic+rerank,hybrid+rerank`).
- `--output`: Optional path to write the full JSON report (`{"k": <k>, "results": [...]}`).

## Reading the Output Table

The CLI prints a Markdown summary table to stdout:

```markdown
| config | recall@5 | MRR | queries |
| --- | --- | --- | --- |
| semantic | 0.850 | 0.725 | 20 |
| hybrid | 0.900 | 0.800 | 20 |
| semantic+rerank | skipped | skipped | 0 |
| hybrid+rerank | skipped | skipped | 0 |
```

- **`skipped`**: Shown when a `+rerank` configuration receives `503` (reranker unavailable/disabled on the server). Other configurations still run and report normally.

## Evaluating Parser & Chunker Changes (A/B Protocol)

Run each arm in a **separate clean tenant** (at most 100 ready documents) using the same golden dataset and compare `recall@5` and `MRR` across query slices (tabular, multi-column, and narrative).

1. **End-to-end A/B (Phase 24 vs Phase 25):**
   - **Control:** build/run the **Phase 24 image** (`PARSER_VERSION=multiformat-v1`, `CHUNKER_VERSION=chars-v1`, `CHUNK_SIZE_CHARS=4000`, `CHUNK_OVERLAP_CHARS=400`), ingest the corpus into a clean tenant, and run `python -m app.evaluation --dataset ../../eval/golden.jsonl --api-key "$CONTROL_KEY" --output control.json`.
   - **Treatment:** build/run the **Phase 25 image** (`PARSER_VERSION=parser-v2`, `CHUNKER_VERSION=structure-v1`, `CHUNK_SIZE_CHARS=4000`, `CHUNK_OVERLAP_CHARS=400`), ingest the same corpus into a fresh tenant, and run `python -m app.evaluation --dataset ../../eval/golden.jsonl --api-key "$TREATMENT_KEY" --output treatment.json`.
   - Because `PARSER_VERSION` is a passive metadata label (not a runtime feature flag), setting `PARSER_VERSION=multiformat-v1` on the Phase 25 image still runs the structured PDF extractor; control PDF extraction **must** execute on the Phase 24 image.
2. **Chunker isolation (Phase 25 image):**
   - Keeping the Phase 25 parser and `4000`/`400` window fixed, ingest the corpus into two clean tenants: one with `CHUNKER_VERSION=chars-v1` and one with `CHUNKER_VERSION=structure-v1` (via `parser` env override so queued `document.chunk` payloads select the strategy).
   - Compare `control_chunker.json` vs `treatment_chunker.json` to isolate the gain from Markdown block handling, repeated GFM table headers, and section/sheet context propagation.
3. **Window calibration experiment:**
   - Once the structural delta is measured, compare `CHUNK_SIZE_CHARS=4000` / `CHUNK_OVERLAP_CHARS=400` against `CHUNK_SIZE_CHARS=1500` / `CHUNK_OVERLAP_CHARS=150` (closer to the 256-token window of `all-MiniLM-L6-v2`) with `CHUNKER_VERSION=structure-v1` fixed.
   - Break down `recall@5` and `MRR` separately for tabular, multi-column, and narrative query slices before changing global size defaults.

## Evaluating OCR on Scanned PDFs

Prepare a scanned-PDF slice (for example `eval/scanned.jsonl`) alongside your digital corpus and compare two clean tenants using `app.evaluation`:

1. **Baseline (`parser`, `OCR_ENABLED=false`):** ingest the scanned PDFs on the base parser image and run `--configs hybrid,hybrid+rerank --output ocr_off.json`. Image-only pages emit `low_text_signal=true`, `ocr_applied=false`, produce zero chunks, and typically score `recall@5 = 0.000`.
2. **Treatment (`parser-ocr`, `OCR_ENABLED=true`):** replace `parser` with `parser-ocr` (Compose `--profile ocr --scale parser=0 parser-ocr` or `deployments/k8s/optional/parser-ocr-deployment.yaml`), ingest the same corpus into a fresh tenant, and run `--configs hybrid,hybrid+rerank --output ocr_on.json`.
3. Confirm in `document_pages.metadata` that scanned pages report `ocr_applied=true` and `ocr_engine="tesseract"` with strong `recall@5` lift (target `>= 0.75`), while digital pages remain `ocr_applied=false` with no unnecessary OCR latency.

## Evaluating Answer Context Assembly (`ANSWER_NEIGHBOR_WINDOW` & TTFT)

Context assembly runs only inside `AnswerService` (`POST /answer`), never inside `POST /search`. Retrieval quality (`recall@k` and `MRR` from `python -m app.evaluation`) must remain unchanged across `ANSWER_NEIGHBOR_WINDOW` values.

To run an A/B comparison before raising the default from `0` to `1`:

1. **Retrieval invariance:** Run `python -m app.evaluation` against the search service with `ANSWER_NEIGHBOR_WINDOW=0` and again with `ANSWER_NEIGHBOR_WINDOW=1` (keeping `ANSWER_MAX_CONTEXT_CHARS=16000` and all search/chunker settings fixed). Confirm `recall@k` and `MRR` match across all configured modes.
2. **Arm A (`ANSWER_NEIGHBOR_WINDOW=0`):** Send a fixed set of `POST /answer` queries with `"stream": true` and record client-side TTFT (time to first SSE `delta` event), total response duration, and Prometheus counters `rag_search_llm_requests_total{outcome="ok|invalid_citations|error"}` plus `rag_search_llm_duration_seconds`.
3. **Arm B (`ANSWER_NEIGHBOR_WINDOW=1`):** Repeat the exact same query set with `ANSWER_NEIGHBOR_WINDOW=1` and `ANSWER_MAX_CONTEXT_CHARS=16000`, collecting the same TTFT, duration, and citation-outcome metrics (also checking manual answer completeness on split tables and multi-chunk procedures).
4. **Decision check:** Compare median/p95 TTFT regression and `invalid_citations` rate between `window=0` and `window=1`. Only adopt `ANSWER_NEIGHBOR_WINDOW=1` as the default when answer completeness improves without unacceptable TTFT increase or higher `invalid_citations` / `error` rates.
