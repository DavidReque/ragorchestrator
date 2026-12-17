import argparse
from collections.abc import Callable
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import time

import httpx


class DatasetError(ValueError):
    """Raised when an evaluation dataset file is malformed or empty."""


@dataclass(frozen=True)
class Target:
    filename: str
    pages: tuple[int, ...] | None = None


@dataclass(frozen=True)
class EvalQuery:
    id: str
    query: str
    relevant: tuple[Target, ...]


def _require_non_empty_str(obj: dict, field: str, line_no: int) -> str:
    value = obj.get(field)
    if not isinstance(value, str) or not value.strip():
        raise DatasetError(f"line {line_no}: {field!r} must be a non-empty string")
    return value


def _parse_target(raw: object, line_no: int) -> Target:
    if not isinstance(raw, dict):
        raise DatasetError(f"line {line_no}: target must be an object")

    filename = _require_non_empty_str(raw, "filename", line_no)

    pages: tuple[int, ...] | None = None
    if "pages" in raw and raw["pages"] is not None:
        raw_pages = raw["pages"]
        if not isinstance(raw_pages, list) or not raw_pages:
            raise DatasetError(f"line {line_no}: 'pages' must be a non-empty list")
        parsed_pages: list[int] = []
        for page in raw_pages:
            if not isinstance(page, int) or isinstance(page, bool) or page < 1:
                raise DatasetError(
                    f"line {line_no}: 'pages' entries must be positive integers"
                )
            parsed_pages.append(page)
        pages = tuple(parsed_pages)

    return Target(filename=filename, pages=pages)


def load_dataset(path: Path) -> tuple[EvalQuery, ...]:
    """Load and validate an evaluation dataset from a JSONL file."""
    queries: list[EvalQuery] = []
    seen_ids: set[str] = set()

    for line_no, line in enumerate(
        path.read_text(encoding="utf-8-sig").splitlines(), start=1
    ):
        if not line.strip():
            continue

        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"line {line_no}: invalid JSON") from exc

        if not isinstance(raw, dict):
            raise DatasetError(f"line {line_no}: entry must be a JSON object")

        query_id = _require_non_empty_str(raw, "id", line_no)
        if query_id in seen_ids:
            raise DatasetError(f"line {line_no}: duplicate id {query_id!r}")
        seen_ids.add(query_id)

        query_text = _require_non_empty_str(raw, "query", line_no)

        raw_relevant = raw.get("relevant")
        if not isinstance(raw_relevant, list) or not raw_relevant:
            raise DatasetError(f"line {line_no}: 'relevant' must be a non-empty list")

        targets = tuple(_parse_target(item, line_no) for item in raw_relevant)
        queries.append(EvalQuery(id=query_id, query=query_text, relevant=targets))

    if not queries:
        raise DatasetError("dataset contains no entries")

    return tuple(queries)


def matches(result: dict, target: Target) -> bool:
    """Return whether a search result satisfies a ground-truth target."""
    if result.get("filename") != target.filename:
        return False
    if target.pages is None:
        return True

    page_start = result.get("page_start")
    page_end = result.get("page_end")
    if (
        not isinstance(page_start, int)
        or isinstance(page_start, bool)
        or not isinstance(page_end, int)
        or isinstance(page_end, bool)
    ):
        return False

    return any(page_start <= page <= page_end for page in target.pages)


def score_query(
    results: list[dict], relevant: tuple[Target, ...], k: int
) -> tuple[float, float]:
    """Compute (recall@k, reciprocal_rank@k) for a single query."""
    if not relevant or k <= 0:
        return (0.0, 0.0)

    top_k = results[:k]
    matched_targets = sum(
        1 for target in relevant if any(matches(res, target) for res in top_k)
    )
    recall = matched_targets / len(relevant)

    reciprocal_rank = 0.0
    for idx, res in enumerate(top_k):
        if any(matches(res, target) for target in relevant):
            reciprocal_rank = 1.0 / (idx + 1)
            break

    return (recall, reciprocal_rank)


_MAX_429_RETRIES = 5


class ApiError(Exception):
    """Raised when the search API returns an unexpected error or is unreachable."""


class RerankerUnavailable(Exception):
    """Raised when the search API reports 503 while reranking is enabled."""


def _parse_retry_after(value: str | None) -> float:
    if value is None:
        return 1.0
    try:
        delay = float(value)
    except ValueError:
        return 1.0
    return delay if delay >= 0 else 1.0


class ApiClient:
    """Thin HTTP client for evaluating search and document readiness endpoints."""

    def __init__(
        self,
        client: httpx.Client,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._sleep = sleep

    def _request(
        self,
        method: str,
        path: str,
        *,
        rerank: bool = False,
        **kwargs: object,
    ) -> httpx.Response:
        for attempt in range(_MAX_429_RETRIES + 1):
            try:
                response = self._client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                raise ApiError(f"{method} {path} failed: {exc}") from exc

            if response.status_code == 429:
                if attempt == _MAX_429_RETRIES:
                    raise ApiError(
                        f"{method} {path} returned 429 after {_MAX_429_RETRIES} retries"
                    )
                self._sleep(_parse_retry_after(response.headers.get("Retry-After")))
                continue

            if response.status_code == 503 and rerank:
                raise RerankerUnavailable(f"{method} {path} returned 503")

            if response.status_code != 200:
                raise ApiError(f"{method} {path} returned {response.status_code}")

            return response

        raise AssertionError("unreachable")

    def search(
        self, query: str, limit: int, mode: str, rerank: bool
    ) -> list[dict]:
        """Run a search query and return the raw result items."""
        response = self._request(
            "POST",
            "/search",
            rerank=rerank,
            json={
                "query": query,
                "limit": limit,
                "mode": mode,
                "rerank": rerank,
            },
        )
        return response.json()["results"]

    def ready_filenames(self) -> set[str]:
        """Return filenames of documents whose pipeline_status is 'ready'."""
        response = self._request("GET", "/documents", params={"limit": 100})
        return {
            doc["filename"]
            for doc in response.json()["documents"]
            if doc.get("pipeline_status") == "ready"
        }


@dataclass(frozen=True)
class Config:
    name: str
    mode: str
    rerank: bool


CONFIGS: dict[str, Config] = {
    "semantic": Config("semantic", "semantic", False),
    "hybrid": Config("hybrid", "hybrid", False),
    "semantic+rerank": Config("semantic+rerank", "semantic", True),
    "hybrid+rerank": Config("hybrid+rerank", "hybrid", True),
}


def parse_configs(raw: str) -> tuple[Config, ...]:
    """Parse a comma-separated list of evaluation config names."""
    names = [part.strip() for part in raw.split(",") if part.strip()]
    if not names:
        raise ValueError("at least one config must be specified")

    parsed: list[Config] = []
    for name in names:
        cfg = CONFIGS.get(name)
        if cfg is None:
            raise ValueError(f"unknown config: {name!r}")
        parsed.append(cfg)
    return tuple(parsed)


def evaluate(
    api: ApiClient,
    queries: tuple[EvalQuery, ...],
    configs: tuple[Config, ...],
    k: int,
) -> list[dict]:
    """Evaluate all requested search configurations against a dataset."""
    report: list[dict] = []

    for cfg in configs:
        query_entries: list[dict] = []
        try:
            for query in queries:
                results = api.search(query.query, k, cfg.mode, cfg.rerank)
                recall, reciprocal_rank = score_query(results, query.relevant, k)
                top = [
                    {
                        "filename": item.get("filename"),
                        "page_start": item.get("page_start"),
                        "page_end": item.get("page_end"),
                    }
                    for item in results[:k]
                ]
                query_entries.append(
                    {
                        "id": query.id,
                        "recall": recall,
                        "reciprocal_rank": reciprocal_rank,
                        "top": top,
                    }
                )
        except RerankerUnavailable:
            report.append(
                {
                    "config": cfg.name,
                    "status": "skipped",
                    "recall": None,
                    "mrr": None,
                    "queries": [],
                }
            )
            continue

        mean_recall = sum(entry["recall"] for entry in query_entries) / len(
            query_entries
        )
        mean_mrr = sum(entry["reciprocal_rank"] for entry in query_entries) / len(
            query_entries
        )
        report.append(
            {
                "config": cfg.name,
                "status": "ok",
                "recall": mean_recall,
                "mrr": mean_mrr,
                "queries": query_entries,
            }
        )

    return report


def render_table(report: list[dict], k: int) -> str:
    """Render evaluation results as a Markdown summary table."""
    lines = [
        f"| config | recall@{k} | MRR | queries |",
        "| --- | --- | --- | --- |",
    ]
    for row in report:
        if row["status"] == "skipped":
            lines.append(f"| {row['config']} | skipped | skipped | 0 |")
        else:
            lines.append(
                f"| {row['config']} | {row['recall']:.3f} | {row['mrr']:.3f} | {len(row['queries'])} |"
            )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate RAG search configurations against a JSONL dataset."
    )
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--base-url", default="http://localhost:8080")
    parser.add_argument("--api-key", default=os.environ.get("RAG_API_KEY"))
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument(
        "--configs",
        default="semantic,hybrid,semantic+rerank,hybrid+rerank",
    )
    parser.add_argument("--output", type=Path, default=None)
    return parser


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
) -> int:
    """CLI entrypoint for search evaluation."""
    args = _build_parser().parse_args(argv)

    if not 1 <= args.k <= 50:
        print("error: --k must be between 1 and 50", file=sys.stderr)
        return 2

    if not args.api_key or not args.api_key.strip():
        print(
            "error: API key is required via --api-key or RAG_API_KEY",
            file=sys.stderr,
        )
        return 2

    try:
        configs = parse_configs(args.configs)
        queries = load_dataset(args.dataset)
        client_kwargs: dict[str, object] = {
            "base_url": args.base_url,
            "headers": {"Authorization": f"Bearer {args.api_key}"},
            "timeout": 30.0,
        }
        if transport is not None:
            client_kwargs["transport"] = transport

        with httpx.Client(**client_kwargs) as http_client:
            api = ApiClient(http_client)
            ready = api.ready_filenames()
            needed = {target.filename for q in queries for target in q.relevant}
            missing = sorted(needed - ready)
            if missing:
                raise ValueError(
                    f"missing ready documents in corpus: {', '.join(missing)}"
                )
            report = evaluate(api, queries, configs, args.k)

        print(render_table(report, args.k))
        if args.output is not None:
            payload = {"k": args.k, "results": report}
            args.output.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
    except (DatasetError, ApiError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
