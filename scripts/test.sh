#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT_DIR"

if command -v python >/dev/null 2>&1; then
    PYTHON_CMD=(python)
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_CMD=(python3)
elif command -v py >/dev/null 2>&1; then
    PYTHON_CMD=(py -3)
else
    printf '%s\n' 'python, python3, or py -3 must be available' >&2
    exit 1
fi

run_unit_go() {
    go test ./cmd/api ./internal/admin ./internal/answer ./internal/auth ./internal/config ./internal/documents ./internal/http ./internal/httpjson ./internal/metadata ./internal/observability ./internal/processing ./internal/query ./internal/ratelimit ./internal/search ./internal/status ./internal/storage ./internal/upload -count=1
}

run_unit_python() {
    "${PYTHON_CMD[@]}" -m pytest workers/shared/tests -q
    "${PYTHON_CMD[@]}" -m pytest \
        workers/parser/tests/test_event.py \
        workers/parser/tests/test_extractor.py \
        workers/parser/tests/test_pdf_layout.py \
        workers/parser/tests/test_ocr.py \
        workers/parser/tests/test_text_html_parsers.py \
        workers/parser/tests/test_office_parsers.py \
        workers/parser/tests/test_router.py \
        workers/parser/tests/test_main.py \
        workers/parser/tests/test_worker.py \
        workers/parser/tests/test_deployment_config.py -q
    "${PYTHON_CMD[@]}" -m pytest \
        workers/chunker/tests/test_event.py \
        workers/chunker/tests/test_config.py \
        workers/chunker/tests/test_chunker.py \
        workers/chunker/tests/test_structured_chunker.py \
        workers/chunker/tests/test_worker.py \
        workers/chunker/tests/test_main.py -q
    "${PYTHON_CMD[@]}" -m pytest \
        workers/embedder/tests/test_event.py \
        workers/embedder/tests/test_config.py \
        workers/embedder/tests/test_provider.py \
        workers/embedder/tests/test_worker.py \
        workers/embedder/tests/test_main.py -q
    "${PYTHON_CMD[@]}" -m pytest \
        services/search/tests/test_config.py \
        services/search/tests/test_provider.py \
        services/search/tests/test_reranker.py \
        services/search/tests/test_metrics.py \
        services/search/tests/test_observability.py \
        services/search/tests/test_llm.py \
        services/search/tests/test_service.py \
        services/search/tests/test_context.py \
        services/search/tests/test_answer.py \
        services/search/tests/test_repository_pool.py \
        services/search/tests/test_api.py \
        services/search/tests/test_evaluation.py \
        services/search/tests/test_deployment_config.py -q
}

run_unit() {
    run_unit_go
    run_unit_python
}

run_integration() {
    DATABASE_URL_VALUE="${TEST_DATABASE_URL:-${DATABASE_URL:-}}"
    if [ -z "$DATABASE_URL_VALUE" ]; then
        printf '%s\n' 'TEST_DATABASE_URL or DATABASE_URL must be set for integration tests' >&2
        exit 1
    fi

    export TEST_DATABASE_URL="$DATABASE_URL_VALUE"
    go test ./internal/store -count=1
    "${PYTHON_CMD[@]}" -m pytest workers/parser/tests/test_repository.py workers/chunker/tests/test_repository.py workers/embedder/tests/test_repository.py services/search/tests/test_repository.py services/search/tests/test_migration.py -q
}

case "${1:-unit}" in
    unit)
        run_unit
        ;;
    unit-go)
        run_unit_go
        ;;
    unit-python)
        run_unit_python
        ;;
    integration)
        run_integration
        ;;
    all)
        run_unit
        run_integration
        ;;
    *)
        printf 'Usage: %s {unit|unit-go|unit-python|integration|all}\n' "$0" >&2
        exit 2
        ;;
esac
