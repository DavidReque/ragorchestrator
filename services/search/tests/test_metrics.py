from app.metrics import SearchMetrics


def test_search_metrics_renders_rerank_metrics():
    metrics = SearchMetrics()
    metrics.observe_rerank_request("ok", 0.04)
    metrics.observe_rerank_request("error", 0.2)

    rendered = metrics.render()
    expected_lines = [
        "# TYPE rag_search_rerank_requests_total counter",
        'rag_search_rerank_requests_total{outcome="ok"} 1',
        'rag_search_rerank_requests_total{outcome="error"} 1',
        "# TYPE rag_search_rerank_duration_seconds histogram",
        'rag_search_rerank_duration_seconds_bucket{le="0.025"} 0',
        'rag_search_rerank_duration_seconds_bucket{le="0.05"} 1',
        'rag_search_rerank_duration_seconds_bucket{le="0.25"} 2',
        'rag_search_rerank_duration_seconds_bucket{le="+Inf"} 2',
        "rag_search_rerank_duration_seconds_sum 0.24",
        "rag_search_rerank_duration_seconds_count 2",
    ]
    for line in expected_lines:
        assert line in rendered
