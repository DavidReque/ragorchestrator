from dataclasses import dataclass, field
from threading import Lock

DEFAULT_DURATION_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
)


@dataclass
class _HistogramSeries:
    buckets: list[int] = field(
        default_factory=lambda: [0] * len(DEFAULT_DURATION_BUCKETS)
    )
    count: int = 0
    total_sum: float = 0.0

    def observe(self, duration_seconds: float) -> None:
        value = max(0.0, duration_seconds)
        self.count += 1
        self.total_sum += value
        for idx, bound in enumerate(DEFAULT_DURATION_BUCKETS):
            if value <= bound:
                self.buckets[idx] += 1


class SearchMetrics:
    """Thread-safe Prometheus 0.0.4 metrics registry for services/search."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._http_requests: dict[tuple[str, str, int], int] = {}
        self._http_durations: dict[tuple[str, str], _HistogramSeries] = {}
        self._llm_requests: dict[str, int] = {}
        self._llm_duration = _HistogramSeries()
        self._rerank_requests: dict[str, int] = {}
        self._rerank_duration = _HistogramSeries()

    def observe_http_request(
        self, method: str, path: str, status: int, duration_seconds: float
    ) -> None:
        with self._lock:
            req_key = (method, path, status)
            self._http_requests[req_key] = self._http_requests.get(req_key, 0) + 1

            dur_key = (method, path)
            series = self._http_durations.get(dur_key)
            if series is None:
                series = _HistogramSeries()
                self._http_durations[dur_key] = series
            series.observe(duration_seconds)

    def observe_llm_request(self, outcome: str, duration_seconds: float) -> None:
        with self._lock:
            self._llm_requests[outcome] = self._llm_requests.get(outcome, 0) + 1
            self._llm_duration.observe(duration_seconds)

    def observe_rerank_request(self, outcome: str, duration_seconds: float) -> None:
        with self._lock:
            self._rerank_requests[outcome] = self._rerank_requests.get(outcome, 0) + 1
            self._rerank_duration.observe(duration_seconds)

    def render(self) -> str:
        with self._lock:
            lines: list[str] = [
                "# HELP rag_search_http_requests_total Total number of HTTP requests handled by services/search.",
                "# TYPE rag_search_http_requests_total counter",
            ]
            for method, path, status in sorted(self._http_requests):
                count = self._http_requests[(method, path, status)]
                lines.append(
                    f'rag_search_http_requests_total{{method="{_escape_label(method)}",'
                    f'path="{_escape_label(path)}",status="{status}"}} {count}'
                )

            lines.extend(
                [
                    "# HELP rag_search_http_request_duration_seconds HTTP request latency in seconds.",
                    "# TYPE rag_search_http_request_duration_seconds histogram",
                ]
            )
            for method, path in sorted(self._http_durations):
                series = self._http_durations[(method, path)]
                m_esc = _escape_label(method)
                p_esc = _escape_label(path)
                for idx, bound in enumerate(DEFAULT_DURATION_BUCKETS):
                    lines.append(
                        f'rag_search_http_request_duration_seconds_bucket{{method="{m_esc}",'
                        f'path="{p_esc}",le="{_format_float(bound)}"}} {series.buckets[idx]}'
                    )
                lines.append(
                    f'rag_search_http_request_duration_seconds_bucket{{method="{m_esc}",'
                    f'path="{p_esc}",le="+Inf"}} {series.count}'
                )
                lines.append(
                    f'rag_search_http_request_duration_seconds_sum{{method="{m_esc}",'
                    f'path="{p_esc}"}} {_format_float(series.total_sum)}'
                )
                lines.append(
                    f'rag_search_http_request_duration_seconds_count{{method="{m_esc}",'
                    f'path="{p_esc}"}} {series.count}'
                )

            _append_outcome_operation_metrics(
                lines,
                metric_prefix="rag_search_llm",
                requests_help="Total number of LLM completion calls by outcome.",
                duration_help="LLM completion latency in seconds.",
                requests=self._llm_requests,
                duration=self._llm_duration,
            )
            _append_outcome_operation_metrics(
                lines,
                metric_prefix="rag_search_rerank",
                requests_help="Total number of reranker scoring calls by outcome.",
                duration_help="Reranker scoring latency in seconds.",
                requests=self._rerank_requests,
                duration=self._rerank_duration,
            )

            return "\n".join(lines) + "\n"


def _append_outcome_operation_metrics(
    lines: list[str],
    *,
    metric_prefix: str,
    requests_help: str,
    duration_help: str,
    requests: dict[str, int],
    duration: _HistogramSeries,
) -> None:
    req_metric = f"{metric_prefix}_requests_total"
    dur_metric = f"{metric_prefix}_duration_seconds"
    lines.extend(
        [
            f"# HELP {req_metric} {requests_help}",
            f"# TYPE {req_metric} counter",
        ]
    )
    for outcome in sorted(requests):
        lines.append(
            f'{req_metric}{{outcome="{_escape_label(outcome)}"}} {requests[outcome]}'
        )
    lines.extend(
        [
            f"# HELP {dur_metric} {duration_help}",
            f"# TYPE {dur_metric} histogram",
        ]
    )
    for idx, bound in enumerate(DEFAULT_DURATION_BUCKETS):
        lines.append(
            f'{dur_metric}_bucket{{le="{_format_float(bound)}"}} {duration.buckets[idx]}'
        )
    lines.append(f'{dur_metric}_bucket{{le="+Inf"}} {duration.count}')
    lines.append(f"{dur_metric}_sum {_format_float(duration.total_sum)}")
    lines.append(f"{dur_metric}_count {duration.count}")


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_float(value: float) -> str:
    if value == 0.0:
        return "0"
    return f"{value:.12g}"
