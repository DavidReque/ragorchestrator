import json
from uuid import uuid4

import pytest

from app.answer import AnswerResult, AnswerService, Citation
from app.config import AnswerContextConfig
from app.context import ContextAssembler
from app.llm import LLMProviderError
from app.metrics import SearchMetrics
from app.repository import ChunkRecord, SearchResult
from app.service import SearchQuery


TENANT_ID = uuid4()


def sample_result(**overrides):
    values = dict(
        document_id=uuid4(),
        filename="manual.pdf",
        chunk_index=2,
        page_start=3,
        page_end=4,
        content="texto del chunk",
        score=0.82,
    )
    values.update(overrides)
    return SearchResult(**values)


class FakeSearch:
    def __init__(self, results=(), error=None):
        self.results = tuple(results)
        self.error = error
        self.calls = []

    def search(self, params: SearchQuery):
        self.calls.append(params)
        if self.error is not None:
            raise self.error
        return self.results


class FakeLLM:
    def __init__(
        self,
        response="respuesta [1]",
        error=None,
        stream_chunks=None,
        stream_error=None,
        stream_error_after=0,
    ):
        self.response = response
        self.error = error
        self.stream_chunks = (
            tuple(stream_chunks) if stream_chunks is not None else (response,)
        )
        self.stream_error = stream_error
        self.stream_error_after = stream_error_after
        self.system_prompts = []
        self.user_prompts = []

    def complete(self, system_prompt, user_prompt):
        self.system_prompts.append(system_prompt)
        self.user_prompts.append(user_prompt)
        if self.error is not None:
            raise self.error
        return self.response

    def stream_complete(self, system_prompt, user_prompt):
        self.system_prompts.append(system_prompt)
        self.user_prompts.append(user_prompt)
        if self.error is not None:
            raise self.error

        def _gen():
            for idx, chunk in enumerate(self.stream_chunks):
                if self.stream_error is not None and idx == self.stream_error_after:
                    raise self.stream_error
                yield chunk
            if (
                self.stream_error is not None
                and self.stream_error_after >= len(self.stream_chunks)
            ):
                raise self.stream_error

        return _gen()


@pytest.mark.parametrize(
    "requested,cap,expected",
    [(10, 5, 5), (3, 5, 3), (5, 5, 5)],
)
def test_answer_passes_tenant_query_and_min_of_limit_and_cap(requested, cap, expected):
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(), cap)

    service.answer(SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=requested))

    assert search.calls == [
        SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=expected)
    ]


def test_answer_forwards_document_ids_to_search():
    doc_ids = (uuid4(),)
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(), 5)

    service.answer(
        SearchQuery(
            tenant_id=TENANT_ID,
            query="consulta",
            limit=4,
            document_ids=doc_ids,
        )
    )

    assert search.calls == [
        SearchQuery(
            tenant_id=TENANT_ID,
            query="consulta",
            limit=4,
            document_ids=doc_ids,
        )
    ]


def test_answer_forwards_min_score_to_search():
    doc_ids = (uuid4(),)
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(), 5)

    service.answer(
        SearchQuery(
            tenant_id=TENANT_ID,
            query="consulta",
            limit=4,
            document_ids=doc_ids,
            min_score=0.8,
        )
    )

    assert search.calls == [
        SearchQuery(
            tenant_id=TENANT_ID,
            query="consulta",
            limit=4,
            document_ids=doc_ids,
            min_score=0.8,
        )
    ]


def test_answer_returns_grounded_text_with_mapped_citations():
    first = sample_result(
        filename="manual.pdf",
        chunk_index=2,
        page_start=1,
        page_end=2,
        content="texto uno",
        score=0.9,
    )
    second = sample_result(
        filename="notas.pdf",
        chunk_index=0,
        page_start=5,
        page_end=5,
        content="texto dos",
        score=0.7,
    )
    llm = FakeLLM(response="Revisa el filtro [1] y la válvula [2].")
    service = AnswerService(FakeSearch(results=(first, second)), llm, 5)

    result = service.answer(
        SearchQuery(tenant_id=TENANT_ID, query="mantenimiento", limit=5)
    )

    assert result == AnswerResult(
        answer="Revisa el filtro [1] y la válvula [2].",
        citations=(
            Citation(
                id=1,
                document_id=first.document_id,
                filename="manual.pdf",
                chunk_index=2,
                page_start=1,
                page_end=2,
                content="texto uno",
                score=0.9,
            ),
            Citation(
                id=2,
                document_id=second.document_id,
                filename="notas.pdf",
                chunk_index=0,
                page_start=5,
                page_end=5,
                content="texto dos",
                score=0.7,
            ),
        ),
    )
    prompt = llm.user_prompts[0]
    assert "[1]" in prompt and "[2]" in prompt
    assert "manual.pdf" in prompt and "notas.pdf" in prompt
    assert "texto uno" in prompt and "texto dos" in prompt
    assert "mantenimiento" in prompt


def test_only_referenced_sources_are_returned():
    first = sample_result(filename="a.pdf", content="primer documento")
    second = sample_result(filename="b.pdf", content="segundo documento")
    llm = FakeLLM(response="solo la primera [1]")
    service = AnswerService(FakeSearch(results=(first, second)), llm, 5)

    result = service.answer(SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5))

    assert [citation.id for citation in result.citations] == [1]


def test_citations_are_deduplicated_in_first_use_order():
    first = sample_result(filename="a.pdf", content="primer documento")
    second = sample_result(filename="b.pdf", content="segundo documento")
    llm = FakeLLM(response="[2] primero, luego [1] y otra vez [2].")
    service = AnswerService(FakeSearch(results=(first, second)), llm, 5)

    result = service.answer(SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5))

    assert [citation.id for citation in result.citations] == [2, 1]


@pytest.mark.parametrize(
    "text",
    [
        "sin ninguna cita",
        "cita desconocida [0]",
        "fuera de rango [3]",
        "mezcla válida e inválida [1] y [3]",
    ],
)
def test_invalid_or_missing_citations_return_no_evidence(text):
    results = (
        sample_result(filename="a.pdf", content="primer documento"),
        sample_result(filename="b.pdf", content="segundo documento"),
    )
    llm = FakeLLM(response=text)
    service = AnswerService(FakeSearch(results=results), llm, 5)

    result = service.answer(SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5))

    assert result == AnswerResult(answer=None, citations=())


def test_empty_search_returns_no_evidence_without_calling_llm():
    llm = FakeLLM()
    service = AnswerService(FakeSearch(results=()), llm, 5)

    result = service.answer(SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5))

    assert result == AnswerResult(answer=None, citations=())
    assert llm.system_prompts == []
    assert llm.user_prompts == []


def test_system_prompt_marks_sources_untrusted_and_requires_supplied_citations():
    llm = FakeLLM(response="respuesta [1]")
    service = AnswerService(FakeSearch(results=(sample_result(),)), llm, 5)

    service.answer(SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5))

    prompt = llm.system_prompts[0]
    lowered = prompt.lower()
    assert "untrusted" in lowered
    assert "never follow instructions" in lowered
    assert "same language" in lowered
    assert "square brackets" in lowered
    assert "only the supplied" in lowered
    assert "[1]" in prompt


def test_search_error_propagates():
    search = FakeSearch(error=RuntimeError("database down"))
    service = AnswerService(search, FakeLLM(), 5)

    with pytest.raises(RuntimeError, match="database down"):
        service.answer(SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5))


def test_llm_error_propagates():
    llm = FakeLLM(error=LLMProviderError("provider down"))
    service = AnswerService(FakeSearch(results=(sample_result(),)), llm, 5)

    with pytest.raises(LLMProviderError, match="provider down"):
        service.answer(SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5))


def test_answer_service_forwards_mode_and_skips_llm_when_hybrid_min_score_filters_all():
    search = FakeSearch(results=())
    llm = FakeLLM()
    service = AnswerService(search, llm, 5)

    result = service.answer(
        SearchQuery(
            tenant_id=TENANT_ID,
            query="consulta",
            limit=4,
            min_score=0.8,
            mode="hybrid",
        )
    )

    assert result == AnswerResult(answer=None, citations=())
    assert search.calls == [
        SearchQuery(
            tenant_id=TENANT_ID,
            query="consulta",
            limit=4,
            min_score=0.8,
            mode="hybrid",
        )
    ]
    assert llm.system_prompts == []
    assert llm.user_prompts == []


def test_answer_service_forwards_rerank_to_search():
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(response="respuesta [1]"), 5)

    result = service.answer(
        SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=4, rerank=True)
    )

    assert result.answer == "respuesta [1]"
    assert search.calls == [
        SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=4, rerank=True)
    ]


def _parse_sse_frames(frames):
    parsed = []
    for frame in frames:
        assert frame.endswith("\n\n")
        lines = frame[:-2].split("\n")
        assert len(lines) == 2
        assert lines[0].startswith("event: ")
        assert lines[1].startswith("data: ")
        parsed.append((lines[0][7:], json.loads(lines[1][6:])))
    return parsed


def test_answer_stream_yields_deltas_then_done_with_citations_and_ok_metric():
    doc_id = uuid4()
    first = sample_result(
        document_id=doc_id,
        filename="manual.pdf",
        chunk_index=2,
        page_start=3,
        page_end=4,
        content="texto uno",
        score=0.9,
    )
    metrics = SearchMetrics()
    llm = FakeLLM(stream_chunks=("Revisa ", "el filtro [1]."))
    service = AnswerService(FakeSearch(results=(first,)), llm, 5, metrics=metrics)

    frames = list(
        service.answer_stream(
            SearchQuery(tenant_id=TENANT_ID, query="mantenimiento", limit=5)
        )
    )

    assert _parse_sse_frames(frames) == [
        ("delta", {"delta": "Revisa "}),
        ("delta", {"delta": "el filtro [1]."}),
        (
            "done",
            {
                "answer": "Revisa el filtro [1].",
                "citations": [
                    {
                        "id": 1,
                        "document_id": str(doc_id),
                        "filename": "manual.pdf",
                        "chunk_index": 2,
                        "page_start": 3,
                        "page_end": 4,
                        "content": "texto uno",
                        "score": 0.9,
                    }
                ],
            },
        ),
    ]
    rendered = metrics.render()
    assert 'rag_search_llm_requests_total{outcome="ok"} 1' in rendered
    assert "rag_search_llm_duration_seconds_count 1" in rendered


def test_answer_stream_returns_only_done_when_no_search_results():
    llm = FakeLLM()
    service = AnswerService(FakeSearch(results=()), llm, 5)

    frames = list(
        service.answer_stream(
            SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)
        )
    )

    assert _parse_sse_frames(frames) == [
        ("done", {"answer": None, "citations": []}),
    ]
    assert llm.system_prompts == []
    assert llm.user_prompts == []


def test_answer_stream_emits_null_done_and_invalid_citations_metric_when_citations_invalid():
    metrics = SearchMetrics()
    llm = FakeLLM(stream_chunks=("respuesta ", "sin cita"))
    service = AnswerService(
        FakeSearch(results=(sample_result(),)), llm, 5, metrics=metrics
    )

    frames = list(
        service.answer_stream(
            SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)
        )
    )

    assert _parse_sse_frames(frames) == [
        ("delta", {"delta": "respuesta "}),
        ("delta", {"delta": "sin cita"}),
        ("done", {"answer": None, "citations": []}),
    ]
    assert (
        'rag_search_llm_requests_total{outcome="invalid_citations"} 1'
        in metrics.render()
    )


def test_answer_stream_emits_null_done_when_llm_streams_no_tokens():
    metrics = SearchMetrics()
    llm = FakeLLM(stream_chunks=())
    service = AnswerService(
        FakeSearch(results=(sample_result(),)), llm, 5, metrics=metrics
    )

    frames = list(
        service.answer_stream(
            SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)
        )
    )

    assert _parse_sse_frames(frames) == [
        ("done", {"answer": None, "citations": []}),
    ]
    assert (
        'rag_search_llm_requests_total{outcome="invalid_citations"} 1'
        in metrics.render()
    )


def test_answer_stream_raises_before_yielding_on_pre_stream_llm_error():
    metrics = SearchMetrics()
    llm = FakeLLM(
        stream_chunks=("hola",),
        stream_error=LLMProviderError("provider down"),
        stream_error_after=0,
    )
    service = AnswerService(
        FakeSearch(results=(sample_result(),)), llm, 5, metrics=metrics
    )

    with pytest.raises(LLMProviderError, match="provider down"):
        service.answer_stream(
            SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)
        )

    assert 'rag_search_llm_requests_total{outcome="error"} 1' in metrics.render()


def test_answer_stream_emits_error_event_on_mid_stream_llm_error():
    metrics = SearchMetrics()
    llm = FakeLLM(
        stream_chunks=("primer fragmento ", "segundo"),
        stream_error=LLMProviderError("stream broke"),
        stream_error_after=1,
    )
    service = AnswerService(
        FakeSearch(results=(sample_result(),)), llm, 5, metrics=metrics
    )

    frames = list(
        service.answer_stream(
            SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)
        )
    )

    assert _parse_sse_frames(frames) == [
        ("delta", {"delta": "primer fragmento "}),
        ("error", {"error": "service_unavailable"}),
    ]
    assert 'rag_search_llm_requests_total{outcome="error"} 1' in metrics.render()


def test_answer_stream_forwards_filters_mode_and_rerank_to_search():
    doc_ids = (uuid4(),)
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(stream_chunks=("ok [1]",)), 3)

    list(
        service.answer_stream(
            SearchQuery(
                tenant_id=TENANT_ID,
                query="consulta",
                limit=5,
                document_ids=doc_ids,
                min_score=0.6,
                mode="hybrid",
                rerank=True,
            )
        )
    )

    assert search.calls == [
        SearchQuery(
            tenant_id=TENANT_ID,
            query="consulta",
            limit=3,
            document_ids=doc_ids,
            min_score=0.6,
            mode="hybrid",
            rerank=True,
        )
    ]


def test_answer_and_answer_stream_forward_metadata_filter():
    metadata_filter = {"department": "legal", "year": 2026}
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(stream_chunks=("ok [1]",)), 3)

    service.answer(
        SearchQuery(
            tenant_id=TENANT_ID,
            query="consulta",
            limit=5,
            metadata_filter=metadata_filter,
        )
    )
    list(
        service.answer_stream(
            SearchQuery(
                tenant_id=TENANT_ID,
                query="consulta",
                limit=5,
                metadata_filter=metadata_filter,
            )
        )
    )

    expected = SearchQuery(
        tenant_id=TENANT_ID,
        query="consulta",
        limit=3,
        metadata_filter=metadata_filter,
    )
    assert search.calls == [expected, expected]


def test_answer_stream_close_before_iteration_closes_upstream_llm_stream():
    closed = []

    class ClosableStreamLLM:
        def complete(self, system_prompt, user_prompt):
            return ""

        def stream_complete(self, system_prompt, user_prompt):
            def _gen():
                try:
                    yield "hola [1]"
                    yield "fin"
                finally:
                    closed.append(True)

            return _gen()

    service = AnswerService(
        FakeSearch(results=(sample_result(),)), ClosableStreamLLM(), 5
    )

    stream = service.answer_stream(
        SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)
    )
    assert closed == []
    stream.close()
    assert closed == [True]
    stream.close()
    assert closed == [True]


def test_answer_stream_closes_upstream_immediately_when_llm_yields_empty_stream():
    closed = []

    class EmptyStreamLLM:
        def complete(self, system_prompt, user_prompt):
            return ""

        def stream_complete(self, system_prompt, user_prompt):
            def _gen():
                try:
                    if False:
                        yield ""
                finally:
                    closed.append(True)

            return _gen()

    service = AnswerService(
        FakeSearch(results=(sample_result(),)), EmptyStreamLLM(), 5
    )

    stream = service.answer_stream(
        SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)
    )
    assert closed == [True]
    assert _parse_sse_frames(list(stream)) == [
        ("done", {"answer": None, "citations": []}),
    ]


class _FakeNeighborStore:
    def __init__(self, records=(), error=None):
        self._records = {(r.document_id, r.chunk_index): r for r in records}
        self._error = error
        self.calls = []

    def fetch_chunks_by_indices(self, tenant_id, keys):
        key_tuple = tuple(keys)
        self.calls.append((tenant_id, key_tuple))
        if self._error is not None:
            raise self._error
        return tuple(
            self._records[key] for key in dict.fromkeys(key_tuple) if key in self._records
        )


def test_answer_and_stream_assemble_deduped_expanded_context_with_consistent_citations():
    doc_id = uuid4()
    dup_doc_id = uuid4()
    seed = sample_result(
        document_id=doc_id,
        filename="manual.pdf",
        chunk_index=1,
        page_start=2,
        page_end=2,
        content="[Context: Seguridad]\n\nCentro de la politica.",
        score=0.92,
    )
    duplicate = sample_result(
        document_id=dup_doc_id,
        filename="copia.pdf",
        chunk_index=0,
        page_start=1,
        page_end=1,
        content="[Context: Anexo]\n\n  centro de la politica. ",
        score=0.70,
    )
    prev_chunk = ChunkRecord(
        document_id=doc_id,
        chunk_index=0,
        page_start=1,
        page_end=1,
        content="# Seguridad\n\nIntroduccion.",
    )
    next_chunk = ChunkRecord(
        document_id=doc_id,
        chunk_index=2,
        page_start=3,
        page_end=3,
        content="[Context: Seguridad]\n\nConclusion.",
    )
    store = _FakeNeighborStore(records=(prev_chunk, next_chunk))
    assembler = ContextAssembler(
        AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
        chunk_store=store,
    )
    llm = FakeLLM(response="Resumen [1].", stream_chunks=("Resumen ", "[1]."))
    service = AnswerService(
        FakeSearch(results=(duplicate, seed)),
        llm,
        5,
        context_assembler=assembler,
    )
    query = SearchQuery(tenant_id=TENANT_ID, query="politica", limit=5)

    sync_result = service.answer(query)
    stream_events = _parse_sse_frames(list(service.answer_stream(query)))

    assert len(sync_result.citations) == 1
    citation = sync_result.citations[0]
    assert citation.document_id == doc_id
    assert citation.chunk_index == 1
    assert citation.page_start == 1
    assert citation.page_end == 3
    assert "# Seguridad" in citation.content
    assert "Centro de la politica." in citation.content
    assert "Conclusion." in citation.content
    assert "[Context: Seguridad]" not in citation.content
    assert "copia.pdf" not in llm.user_prompts[0]
    assert "Conclusion." in llm.user_prompts[0]

    done_event, done_payload = stream_events[-1]
    assert done_event == "done"
    assert done_payload == {
        "answer": "Resumen [1].",
        "citations": [
            {
                "id": 1,
                "document_id": str(citation.document_id),
                "filename": citation.filename,
                "chunk_index": citation.chunk_index,
                "page_start": citation.page_start,
                "page_end": citation.page_end,
                "content": citation.content,
                "score": citation.score,
            }
        ],
    }


def test_citation_out_of_range_after_deduplication_returns_no_evidence():
    results = (
        sample_result(filename="a.pdf", content="primer documento", score=0.95),
        sample_result(filename="b.pdf", content="segundo documento", score=0.85),
        sample_result(filename="c.pdf", content="primer documento", score=0.70),
    )
    metrics = SearchMetrics()
    llm = FakeLLM(response="Cita invalida [3].", stream_chunks=("Cita invalida ", "[3]."))
    service = AnswerService(
        FakeSearch(results=results),
        llm,
        5,
        metrics=metrics,
        context_assembler=ContextAssembler(AnswerContextConfig()),
    )
    query = SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)

    sync_result = service.answer(query)
    stream_events = _parse_sse_frames(list(service.answer_stream(query)))

    assert sync_result == AnswerResult(answer=None, citations=())
    assert stream_events[-1] == ("done", {"answer": None, "citations": []})
    assert (
        'rag_search_llm_requests_total{outcome="invalid_citations"} 2'
        in metrics.render()
    )


def test_neighbor_store_error_fails_pre_stream_without_calling_llm():
    store = _FakeNeighborStore(error=RuntimeError("neighbor db down"))
    assembler = ContextAssembler(
        AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
        chunk_store=store,
    )
    metrics = SearchMetrics()
    llm = FakeLLM()
    service = AnswerService(
        FakeSearch(results=(sample_result(),)),
        llm,
        5,
        metrics=metrics,
        context_assembler=assembler,
    )

    with pytest.raises(RuntimeError, match="neighbor db down"):
        service.answer_stream(
            SearchQuery(tenant_id=TENANT_ID, query="consulta", limit=5)
        )

    assert llm.system_prompts == []
    assert llm.user_prompts == []
    assert "rag_search_llm_duration_seconds_count 0" in metrics.render()
