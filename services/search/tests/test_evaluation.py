import json

import httpx
import pytest

from app.evaluation import (
    CONFIGS,
    ApiClient,
    ApiError,
    DatasetError,
    EvalQuery,
    RerankerUnavailable,
    Target,
    evaluate,
    load_dataset,
    main,
    matches,
    parse_configs,
    render_table,
    score_query,
)


def test_load_dataset_parses_valid_lines_and_skips_blank(tmp_path):
    path = tmp_path / "d.jsonl"
    path.write_bytes(
        "\ufeff".encode()
        + b'{"id":"q1","query":"a","relevant":[{"filename":"x.pdf","pages":[2]}]}\r\n\r\n'
        b'{"id":"q2","query":"b","relevant":[{"filename":"y.pdf"}]}\n'
    )
    assert load_dataset(path) == (
        EvalQuery("q1", "a", (Target("x.pdf", (2,)),)),
        EvalQuery("q2", "b", (Target("y.pdf"),)),
    )


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        '{"query":"a","relevant":[{"filename":"x.pdf"}]}',
        '{"id":"q","query":" ","relevant":[{"filename":"x.pdf"}]}',
        '{"id":"q","query":"a","relevant":[]}',
        '{"id":"q","query":"a","relevant":[{"filename":""}]}',
        '{"id":"q","query":"a","relevant":[{"filename":"x.pdf","pages":[]}]}',
        '{"id":"q","query":"a","relevant":[{"filename":"x.pdf","pages":[0]}]}',
        '{"id":"q","query":"a","relevant":[{"filename":"x.pdf","pages":[true]}]}',
    ],
)
def test_load_dataset_rejects_invalid_line_with_line_number(tmp_path, line):
    path = tmp_path / "d.jsonl"
    path.write_text('{"id":"ok","query":"a","relevant":[{"filename":"x.pdf"}]}\n' + line + "\n")
    with pytest.raises(DatasetError, match="line 2"):
        load_dataset(path)


def test_load_dataset_rejects_duplicate_id(tmp_path):
    path = tmp_path / "d.jsonl"
    path.write_text(
        '{"id":"dup","query":"a","relevant":[{"filename":"x.pdf"}]}\n'
        '{"id":"dup","query":"b","relevant":[{"filename":"y.pdf"}]}\n'
    )
    with pytest.raises(DatasetError, match="line 2"):
        load_dataset(path)


def test_load_dataset_rejects_empty_file(tmp_path):
    path = tmp_path / "d.jsonl"
    path.write_text("\n   \r\n")
    with pytest.raises(DatasetError):
        load_dataset(path)


def r(filename, start=1, end=1):
    return {"filename": filename, "page_start": start, "page_end": end}


def test_matches_filename_without_pages():
    assert matches(r("x.pdf", 7, 9), Target("x.pdf"))
    assert not matches(r("y.pdf"), Target("x.pdf"))


def test_matches_requires_page_overlap():
    assert matches(r("x.pdf", 2, 4), Target("x.pdf", (4, 10)))
    assert not matches(r("x.pdf", 2, 3), Target("x.pdf", (4,)))


def test_score_query_partial_recall_and_rank():
    results = [r("z.pdf"), r("z.pdf"), r("x.pdf"), r("x.pdf")]
    assert score_query(results, (Target("x.pdf"), Target("y.pdf")), k=5) == (
        0.5,
        pytest.approx(1 / 3),
    )


def test_score_query_only_counts_top_k():
    assert score_query([r("z.pdf"), r("x.pdf")], (Target("x.pdf"),), k=1) == (0.0, 0.0)


def test_score_query_no_results():
    assert score_query([], (Target("x.pdf"),), k=5) == (0.0, 0.0)


def api(handler, sleeps=None):
    sleep_fn = sleeps.append if sleeps is not None else (lambda _: None)
    return ApiClient(
        httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t"),
        sleep=sleep_fn,
    )


def test_search_posts_expected_body_and_returns_results():
    def handler(request):
        assert request.url.path == "/search"
        assert json.loads(request.content) == {
            "query": "q",
            "limit": 5,
            "mode": "hybrid",
            "rerank": True,
        }
        return httpx.Response(
            200,
            json={"results": [{"filename": "x.pdf", "page_start": 1, "page_end": 1}]},
        )

    client = api(handler)
    assert client.search("q", 5, "hybrid", True) == [
        {"filename": "x.pdf", "page_start": 1, "page_end": 1}
    ]


def test_search_retries_429_using_retry_after():
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "3"}),
            httpx.Response(429, headers={"Retry-After": "soon"}),
            httpx.Response(200, json={"results": []}),
        ]
    )
    sleeps = []
    client = api(lambda _: next(responses), sleeps)
    assert client.search("q", 5, "semantic", False) == []
    assert sleeps == [3.0, 1.0]


def test_search_gives_up_after_five_retries():
    sleeps = []
    client = api(lambda _: httpx.Response(429), sleeps)
    with pytest.raises(ApiError):
        client.search("q", 5, "hybrid", False)
    assert len(sleeps) == 5


def test_search_503_with_rerank_raises_reranker_unavailable():
    client = api(lambda _: httpx.Response(503))
    with pytest.raises(RerankerUnavailable):
        client.search("q", 5, "hybrid", True)
    with pytest.raises(ApiError):
        client.search("q", 5, "hybrid", False)


def test_search_unexpected_status_raises_api_error():
    client = api(lambda _: httpx.Response(500))
    with pytest.raises(ApiError, match="500"):
        client.search("q", 5, "hybrid", False)


def test_ready_filenames_returns_only_pipeline_ready():
    def handler(request):
        assert request.url.path == "/documents"
        assert request.url.params["limit"] == "100"
        return httpx.Response(
            200,
            json={
                "documents": [
                    {"filename": "a.pdf", "status": "completed", "pipeline_status": "ready"},
                    {"filename": "b.pdf", "status": "completed", "pipeline_status": "processing"},
                    {"filename": "c.pdf", "status": "failed", "pipeline_status": "failed"},
                ]
            },
        )

    client = api(handler)
    assert client.ready_filenames() == {"a.pdf"}


def test_parse_configs():
    assert [c.name for c in parse_configs("hybrid, semantic+rerank")] == [
        "hybrid",
        "semantic+rerank",
    ]
    with pytest.raises(ValueError):
        parse_configs("bm25")
    with pytest.raises(ValueError):
        parse_configs(" , ")


def test_evaluate_aggregates_and_skips_unavailable_reranker():
    class FakeApi:
        def search(self, query, limit, mode, rerank):
            if rerank:
                raise RerankerUnavailable("unavailable")
            return [r("z.pdf"), r("x.pdf", 2, 2)]

    queries = (EvalQuery("q1", "query one", (Target("x.pdf"),)),)
    report = evaluate(
        FakeApi(),
        queries,
        (CONFIGS["semantic"], CONFIGS["semantic+rerank"]),
        k=5,
    )
    assert report[0]["status"] == "ok"
    assert report[0]["recall"] == 1.0
    assert report[0]["mrr"] == 0.5
    assert report[0]["queries"] == [
        {
            "id": "q1",
            "recall": 1.0,
            "reciprocal_rank": 0.5,
            "top": [
                {"filename": "z.pdf", "page_start": 1, "page_end": 1},
                {"filename": "x.pdf", "page_start": 2, "page_end": 2},
            ],
        }
    ]
    assert report[1] == {
        "config": "semantic+rerank",
        "status": "skipped",
        "recall": None,
        "mrr": None,
        "queries": [],
    }


def test_render_table():
    report = [
        {"config": "semantic", "status": "ok", "recall": 1.0, "mrr": 0.5, "queries": [{}]},
        {
            "config": "semantic+rerank",
            "status": "skipped",
            "recall": None,
            "mrr": None,
            "queries": [],
        },
    ]
    table = render_table(report, 5)
    assert "| config | recall@5 | MRR | queries |" in table
    assert "| semantic | 1.000 | 0.500 | 1 |" in table
    assert "| semantic+rerank | skipped | skipped | 0 |" in table


def _write_dataset(tmp_path, lines=None):
    path = tmp_path / "dataset.jsonl"
    content = lines or ['{"id":"q1","query":"hello","relevant":[{"filename":"x.pdf"}]}']
    path.write_text("\n".join(content) + "\n", encoding="utf-8")
    return path


def test_main_happy_path_prints_table_and_writes_report(tmp_path, capsys):
    dataset = _write_dataset(tmp_path)
    out_file = tmp_path / "report.json"

    def handler(request):
        if request.url.path == "/documents":
            return httpx.Response(
                200,
                json={
                    "documents": [
                        {
                            "filename": "x.pdf",
                            "status": "completed",
                            "pipeline_status": "ready",
                        }
                    ]
                },
            )
        if request.url.path == "/search":
            return httpx.Response(
                200,
                json={"results": [{"filename": "x.pdf", "page_start": 1, "page_end": 1}]},
            )
        return httpx.Response(404)

    code = main(
        [
            "--dataset",
            str(dataset),
            "--api-key",
            "secret-key",
            "--configs",
            "semantic",
            "--output",
            str(out_file),
        ],
        transport=httpx.MockTransport(handler),
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "| semantic | 1.000 | 1.000 | 1 |" in captured.out
    assert "secret-key" not in captured.out
    assert "secret-key" not in captured.err

    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["k"] == 5
    assert len(data["results"]) == 1
    assert data["results"][0]["config"] == "semantic"
    assert "secret-key" not in out_file.read_text(encoding="utf-8")


def test_main_missing_corpus_files_exits_2(tmp_path, capsys):
    dataset = _write_dataset(
        tmp_path,
        ['{"id":"q1","query":"hello","relevant":[{"filename":"x.pdf"},{"filename":"y.pdf"}]}'],
    )
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            json={
                "documents": [
                    {
                        "filename": "x.pdf",
                        "status": "completed",
                        "pipeline_status": "ready",
                    }
                ]
            },
        )
    )
    code = main(
        ["--dataset", str(dataset), "--api-key", "secret-key"],
        transport=transport,
    )
    assert code == 2
    assert "y.pdf" in capsys.readouterr().err


def test_main_without_api_key_exits_2(monkeypatch, tmp_path):
    monkeypatch.delenv("RAG_API_KEY", raising=False)
    dataset = _write_dataset(tmp_path)
    assert main(["--dataset", str(dataset)]) == 2


def test_main_http_error_exits_2_without_leaking_key(tmp_path, capsys):
    dataset = _write_dataset(tmp_path)
    transport = httpx.MockTransport(lambda _: httpx.Response(500))
    code = main(
        ["--dataset", str(dataset), "--api-key", "secret-key"],
        transport=transport,
    )
    assert code == 2
    captured = capsys.readouterr()
    assert "secret-key" not in captured.out
    assert "secret-key" not in captured.err


def test_main_rejects_k_out_of_range(tmp_path):
    dataset = _write_dataset(tmp_path)
    assert main(["--dataset", str(dataset), "--api-key", "k", "--k", "0"]) == 2
    assert main(["--dataset", str(dataset), "--api-key", "k", "--k", "51"]) == 2
