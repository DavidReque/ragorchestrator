from uuid import uuid4

import pytest

from app.answer import AnswerResult, AnswerService, Citation
from app.llm import LLMProviderError
from app.repository import SearchResult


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

    def search(
        self,
        tenant_id,
        query,
        limit,
        document_ids=None,
        min_score=None,
        mode="semantic",
        rerank=False,
    ):
        self.calls.append(
            (tenant_id, query, limit, document_ids, min_score, mode, rerank)
        )
        if self.error is not None:
            raise self.error
        return self.results


class FakeLLM:
    def __init__(self, response="respuesta [1]", error=None):
        self.response = response
        self.error = error
        self.system_prompts = []
        self.user_prompts = []

    def complete(self, system_prompt, user_prompt):
        self.system_prompts.append(system_prompt)
        self.user_prompts.append(user_prompt)
        if self.error is not None:
            raise self.error
        return self.response


@pytest.mark.parametrize(
    "requested,cap,expected",
    [(10, 5, 5), (3, 5, 3), (5, 5, 5)],
)
def test_answer_passes_tenant_query_and_min_of_limit_and_cap(requested, cap, expected):
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(), cap)

    service.answer(TENANT_ID, "consulta", requested)

    assert search.calls == [(TENANT_ID, "consulta", expected, None, None, "semantic", False)]


def test_answer_forwards_document_ids_to_search():
    doc_ids = (uuid4(),)
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(), 5)

    service.answer(TENANT_ID, "consulta", 4, doc_ids)

    assert search.calls == [(TENANT_ID, "consulta", 4, doc_ids, None, "semantic", False)]


def test_answer_forwards_min_score_to_search():
    doc_ids = (uuid4(),)
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(), 5)

    service.answer(TENANT_ID, "consulta", 4, doc_ids, 0.8)

    assert search.calls == [(TENANT_ID, "consulta", 4, doc_ids, 0.8, "semantic", False)]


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

    result = service.answer(TENANT_ID, "mantenimiento", 5)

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
    first = sample_result(filename="a.pdf")
    second = sample_result(filename="b.pdf")
    llm = FakeLLM(response="solo la primera [1]")
    service = AnswerService(FakeSearch(results=(first, second)), llm, 5)

    result = service.answer(TENANT_ID, "consulta", 5)

    assert [citation.id for citation in result.citations] == [1]


def test_citations_are_deduplicated_in_first_use_order():
    first = sample_result(filename="a.pdf")
    second = sample_result(filename="b.pdf")
    llm = FakeLLM(response="[2] primero, luego [1] y otra vez [2].")
    service = AnswerService(FakeSearch(results=(first, second)), llm, 5)

    result = service.answer(TENANT_ID, "consulta", 5)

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
    results = (sample_result(filename="a.pdf"), sample_result(filename="b.pdf"))
    llm = FakeLLM(response=text)
    service = AnswerService(FakeSearch(results=results), llm, 5)

    result = service.answer(TENANT_ID, "consulta", 5)

    assert result == AnswerResult(answer=None, citations=())


def test_empty_search_returns_no_evidence_without_calling_llm():
    llm = FakeLLM()
    service = AnswerService(FakeSearch(results=()), llm, 5)

    result = service.answer(TENANT_ID, "consulta", 5)

    assert result == AnswerResult(answer=None, citations=())
    assert llm.system_prompts == []
    assert llm.user_prompts == []


def test_system_prompt_marks_sources_untrusted_and_requires_supplied_citations():
    llm = FakeLLM(response="respuesta [1]")
    service = AnswerService(FakeSearch(results=(sample_result(),)), llm, 5)

    service.answer(TENANT_ID, "consulta", 5)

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
        service.answer(TENANT_ID, "consulta", 5)


def test_llm_error_propagates():
    llm = FakeLLM(error=LLMProviderError("provider down"))
    service = AnswerService(FakeSearch(results=(sample_result(),)), llm, 5)

    with pytest.raises(LLMProviderError, match="provider down"):
        service.answer(TENANT_ID, "consulta", 5)


def test_answer_service_forwards_mode_and_skips_llm_when_hybrid_min_score_filters_all():
    search = FakeSearch(results=())
    llm = FakeLLM()
    service = AnswerService(search, llm, 5)

    result = service.answer(TENANT_ID, "consulta", 4, None, 0.8, mode="hybrid")

    assert result == AnswerResult(answer=None, citations=())
    assert search.calls == [(TENANT_ID, "consulta", 4, None, 0.8, "hybrid", False)]
    assert llm.system_prompts == []
    assert llm.user_prompts == []


def test_answer_service_forwards_rerank_to_search():
    search = FakeSearch(results=(sample_result(),))
    service = AnswerService(search, FakeLLM(response="respuesta [1]"), 5)

    result = service.answer(TENANT_ID, "consulta", 4, rerank=True)

    assert result.answer == "respuesta [1]"
    assert search.calls == [(TENANT_ID, "consulta", 4, None, None, "semantic", True)]
