from uuid import UUID, uuid4

from app.config import AnswerContextConfig
from app.context import AssembledSource, ContextAssembler
from app.repository import ChunkRecord, SearchResult


class _FakeChunkStore:
    def __init__(self, records: dict[tuple[UUID, int], ChunkRecord]) -> None:
        self._records = records
        self.calls: list[tuple[UUID, tuple[tuple[UUID, int], ...]]] = []

    def fetch_chunks_by_indices(self, tenant_id, keys):
        key_tuple = tuple(keys)
        self.calls.append((tenant_id, key_tuple))
        return tuple(self._records[k] for k in dict.fromkeys(key_tuple) if k in self._records)


def _result(
    doc_id: UUID,
    chunk_index: int,
    content: str,
    score: float,
    *,
    filename: str = "manual.pdf",
    page_start: int = 1,
    page_end: int = 1,
) -> SearchResult:
    return SearchResult(
        document_id=doc_id,
        filename=filename,
        chunk_index=chunk_index,
        page_start=page_start,
        page_end=page_end,
        content=content,
        score=score,
    )


def _chunk(
    doc_id: UUID,
    chunk_index: int,
    content: str,
    *,
    page_start: int = 1,
    page_end: int = 1,
    unit_type: str | None = None,
) -> ChunkRecord:
    return ChunkRecord(
        document_id=doc_id,
        chunk_index=chunk_index,
        page_start=page_start,
        page_end=page_end,
        content=content,
        unit_type=unit_type,
    )


def test_empty_results_return_empty_without_querying_store():
    store = _FakeChunkStore({})
    assembler = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
        chunk_store=store,
    )

    assert assembler.assemble(uuid4(), ()) == ()
    assert store.calls == []


def test_deduplicates_exact_duplicates_ignoring_whitespace_case_and_context_prefix():
    doc_a = uuid4()
    doc_b = uuid4()
    low = _result(
        doc_a,
        0,
        "[Context: Anexo A]\n\nPolitica de Acceso  REMOTO\nactiva.",
        0.70,
        filename="anexo.pdf",
    )
    high = _result(
        doc_b,
        2,
        "[Context: Seguridad]\n\npolitica de acceso remoto activa.",
        0.92,
        filename="seguridad.pdf",
    )

    assembled = ContextAssembler().assemble(uuid4(), (low, high))

    assert len(assembled) == 1
    assert assembled[0] == AssembledSource(
        document_id=doc_b,
        filename="seguridad.pdf",
        chunk_index=2,
        page_start=1,
        page_end=1,
        content=high.content,
        score=0.92,
        chunk_indices=(2,),
    )


def test_deduplicates_near_duplicates_preserving_highest_score():
    doc_a = uuid4()
    doc_b = uuid4()
    shared = (
        "el sistema debe verificar el certificado digital del servidor "
        "antes de establecer cualquier conexion cifrada con clientes externos"
    )
    high = _result(doc_a, 0, f"{shared} inmediatamente", 0.91)
    low = _result(doc_b, 1, f"{shared} siempre", 0.80)

    assembled = ContextAssembler().assemble(uuid4(), (low, high))

    assert len(assembled) == 1
    assert assembled[0].document_id == doc_a
    assert assembled[0].score == 0.91


def test_asymmetric_containment_drops_covered_subset_but_keeps_larger_superset():
    doc_a = uuid4()
    doc_b = uuid4()
    doc_c = uuid4()
    base = " ".join(f"token{i}" for i in range(16))
    extra = " ".join(f"nuevo{i}" for i in range(16))
    subset = " ".join(f"token{i}" for i in range(12))

    # Case 1: higher-scoring winner is longer; shorter subset candidate (>= 10 shingles) is dropped.
    winner_long = _result(doc_a, 0, base, 0.95)
    cand_subset = _result(doc_b, 0, subset, 0.80)
    dropped = ContextAssembler().assemble(uuid4(), (winner_long, cand_subset))
    assert [src.document_id for src in dropped] == [doc_a]

    # Case 2: higher-scoring winner is shorter; larger superset adding substantial new tokens is kept.
    winner_short = _result(doc_b, 0, subset, 0.95)
    cand_superset = _result(doc_c, 0, f"{base} {extra}", 0.80)
    kept = ContextAssembler().assemble(uuid4(), (winner_short, cand_superset))
    assert [src.document_id for src in kept] == [doc_b, doc_c]


def test_neighbor_window_zero_never_queries_chunk_store():
    store = _FakeChunkStore({})
    doc_id = uuid4()
    seed = _result(doc_id, 1, "contenido del chunk", 0.88)

    assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=0, max_context_chars=16_000),
        chunk_store=store,
    ).assemble(uuid4(), (seed,))

    assert store.calls == []
    assert len(assembled) == 1
    assert assembled[0].chunk_indices == (1,)


def test_fuses_adjacent_retrieved_seeds_even_when_neighbor_window_is_zero():
    store = _FakeChunkStore({})
    doc_id = uuid4()
    overlap = "protocolo de calibracion anual del sensor"
    first = _result(
        doc_id,
        1,
        f"# Calibracion\n\nPrimero revise el {overlap}.",
        0.75,
        page_start=2,
        page_end=2,
    )
    second = _result(
        doc_id,
        2,
        f"[Context: Calibracion]\n\n{overlap}.\n\nLuego registre los valores.",
        0.93,
        page_start=3,
        page_end=4,
    )

    assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=0, max_context_chars=16_000),
        chunk_store=store,
    ).assemble(uuid4(), (second, first))

    assert store.calls == []
    assert len(assembled) == 1
    src = assembled[0]
    assert src.chunk_index == 2
    assert src.score == 0.93
    assert src.page_start == 2
    assert src.page_end == 4
    assert src.chunk_indices == (1, 2)
    assert "[Context: Calibracion]" not in src.content
    assert src.content.count(overlap) == 1
    assert "Luego registre los valores." in src.content


def test_neighbor_window_expands_in_single_batched_call_updates_pages_and_dedupes_overlap():
    tenant_id = uuid4()
    doc_id = uuid4()
    overlap = "la valvula principal debe cerrarse por completo"
    c0 = _chunk(
        doc_id,
        0,
        f"# Mantenimiento\n\nAntes de abrir, {overlap}.",
        page_start=2,
        page_end=2,
    )
    c1 = _chunk(
        doc_id,
        1,
        f"[Context: Mantenimiento]\n\n{overlap}.\n\nDespues purgue la linea.",
        page_start=3,
        page_end=3,
    )
    c2 = _chunk(
        doc_id,
        2,
        "[Context: Mantenimiento]\n\nFinalmente verifique la presion.",
        page_start=4,
        page_end=4,
    )
    store = _FakeChunkStore({(doc_id, 0): c0, (doc_id, 1): c1, (doc_id, 2): c2})
    seed = _result(doc_id, 1, c1.content, 0.89, page_start=3, page_end=3)

    assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
        chunk_store=store,
    ).assemble(tenant_id, (seed,))

    assert len(store.calls) == 1
    assert store.calls[0][0] == tenant_id
    assert set(store.calls[0][1]) == {(doc_id, 0), (doc_id, 1), (doc_id, 2)}
    assert len(assembled) == 1
    src = assembled[0]
    assert src.page_start == 2
    assert src.page_end == 4
    assert src.chunk_index == 1
    assert src.chunk_indices == (0, 1, 2)
    assert "[Context: Mantenimiento]" not in src.content
    assert src.content.count(overlap) == 1
    assert "# Mantenimiento" in src.content
    assert "Despues purgue la linea." in src.content
    assert "Finalmente verifique la presion." in src.content


def test_merges_overlapping_neighbor_windows_without_duplicating_shared_chunk():
    doc_id = uuid4()
    chunks = {
        (doc_id, i): _chunk(doc_id, i, f"[Context: Guia]\n\nPaso unico numero {i}.")
        for i in range(1, 6)
    }
    store = _FakeChunkStore(chunks)
    seed_2 = _result(doc_id, 2, chunks[(doc_id, 2)].content, 0.92)
    seed_4 = _result(doc_id, 4, chunks[(doc_id, 4)].content, 0.81)

    assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
        chunk_store=store,
    ).assemble(uuid4(), (seed_2, seed_4))

    assert len(store.calls) == 1
    assert len(assembled) == 1
    src = assembled[0]
    assert src.chunk_indices == (1, 2, 3, 4, 5)
    assert src.chunk_index == 2
    assert src.score == 0.92
    assert src.content.count("Paso unico numero 3.") == 1


def test_stitches_split_gfm_tables_removing_repeated_header():
    doc_id = uuid4()
    c0 = _chunk(
        doc_id,
        0,
        "| Concepto | Monto |\n| --- | --- |\n| Licencias | 100 |",
        page_start=2,
        page_end=2,
        unit_type="sheet",
    )
    c1 = _chunk(
        doc_id,
        1,
        "[Context: Costos]\n\n| Concepto | Monto |\n| --- | --- |\n| Soporte | 250 |",
        page_start=2,
        page_end=2,
        unit_type="sheet",
    )
    store = _FakeChunkStore({(doc_id, 0): c0, (doc_id, 1): c1})
    seed = _result(doc_id, 0, c0.content, 0.90, page_start=2, page_end=2)

    assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
        chunk_store=store,
    ).assemble(uuid4(), (seed,))

    assert len(assembled) == 1
    assert assembled[0].content == (
        "| Concepto | Monto |\n| --- | --- |\n| Licencias | 100 |\n| Soporte | 250 |"
    )


def test_does_not_cross_sheet_or_slide_boundaries():
    doc_id = uuid4()
    sheet_1 = _chunk(doc_id, 0, "[Context: Hoja1]\n\nDatos hoja 1", page_start=1, page_end=1, unit_type="sheet")
    sheet_2 = _chunk(doc_id, 1, "[Context: Hoja1]\n\nDatos hoja 2", page_start=2, page_end=2, unit_type="sheet")
    slide_1 = _chunk(doc_id, 2, "Texto slide 1", page_start=1, page_end=1, unit_type="slide")
    slide_2 = _chunk(doc_id, 3, "Texto slide 2", page_start=2, page_end=2, unit_type="slide")
    store = _FakeChunkStore(
        {
            (doc_id, 0): sheet_1,
            (doc_id, 1): sheet_2,
            (doc_id, 2): slide_1,
            (doc_id, 3): slide_2,
        }
    )

    sheet_assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
        chunk_store=store,
    ).assemble(uuid4(), (_result(doc_id, 0, sheet_1.content, 0.90, page_start=1, page_end=1),))
    assert sheet_assembled[0].chunk_indices == (0,)

    slide_assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
        chunk_store=store,
    ).assemble(uuid4(), (_result(doc_id, 2, slide_1.content, 0.90, page_start=1, page_end=1),))
    assert slide_assembled[0].chunk_indices == (2,)


def test_does_not_cross_incompatible_structure_v1_sections():
    doc_id = uuid4()
    c0 = _chunk(doc_id, 0, "[Context: Intro > Detalles]\n\nAntecedentes.")
    c1 = _chunk(doc_id, 1, "# Precios\n\nTabla base.")
    c2 = _chunk(doc_id, 2, "[Context: Precios]\n\nDescuento anual.")
    c3 = _chunk(doc_id, 3, "[Context: Soporte]\n\nCanales de ayuda.")
    store = _FakeChunkStore(
        {(doc_id, 0): c0, (doc_id, 1): c1, (doc_id, 2): c2, (doc_id, 3): c3}
    )
    seed = _result(doc_id, 2, c2.content, 0.95)

    assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=2, max_context_chars=16_000),
        chunk_store=store,
    ).assemble(uuid4(), (seed,))

    assert len(assembled) == 1
    assert assembled[0].chunk_indices == (1, 2)
    assert "Antecedentes." not in assembled[0].content
    assert "Canales de ayuda." not in assembled[0].content


def test_budget_guarantees_truncated_first_block_when_exceeding_limit():
    doc_id = uuid4()
    store = _FakeChunkStore({})
    long_text = ("palabra " * 60).strip() + "\n\n" + ("final " * 60).strip()
    seed = _result(doc_id, 0, long_text, 0.90)

    assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=1, max_context_chars=200),
        chunk_store=store,
    ).assemble(uuid4(), (seed,))

    assert store.calls == []
    assert len(assembled) == 1
    assert 0 < len(assembled[0].content) <= 200
    assert assembled[0].chunk_indices == (0,)


def test_two_phase_budget_prevents_neighbor_expansion_from_starving_lower_seeds():
    doc_a = uuid4()
    doc_b = uuid4()
    seed_a = _result(doc_a, 1, "A" * 400, 0.95)
    seed_b = _result(doc_b, 0, "B" * 400, 0.85)
    neighbor = _chunk(doc_a, 2, "N" * 400)
    store = _FakeChunkStore(
        {
            (doc_a, 1): _chunk(doc_a, 1, seed_a.content),
            (doc_a, 2): neighbor,
            (doc_b, 0): _chunk(doc_b, 0, seed_b.content),
        }
    )

    assembled = ContextAssembler(
        config=AnswerContextConfig(neighbor_window=1, max_context_chars=1000),
        chunk_store=store,
    ).assemble(uuid4(), (seed_a, seed_b))

    assert len(assembled) == 2
    assert {src.document_id for src in assembled} == {doc_a, doc_b}
    assert sum(len(src.content) for src in assembled) <= 1000
    assert all("N" not in src.content for src in assembled)


def test_orders_documents_by_relevance_and_chunks_within_document_by_reading_order():
    low_uuid = UUID("00000000-0000-0000-0000-000000000001")
    high_uuid = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    results = (
        _result(low_uuid, 0, "documento menos relevante", 0.70),
        _result(high_uuid, 5, "segundo bloque relevante", 0.95),
        _result(high_uuid, 1, "primer bloque relevante", 0.80),
    )

    assembled = ContextAssembler().assemble(uuid4(), results)

    assert [(src.document_id, src.chunk_index) for src in assembled] == [
        (high_uuid, 1),
        (high_uuid, 5),
        (low_uuid, 0),
    ]
