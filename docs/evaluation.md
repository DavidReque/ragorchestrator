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
