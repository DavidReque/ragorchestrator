from contextlib import asynccontextmanager
import json
import logging
import math
import re
import sys
import time
from typing import Any, Literal
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .answer import AnswerService
from .config import DEFAULT_RERANK_MAX_CANDIDATES, Settings
from .llm import ChatCompletionProvider
from .logging_utils import (
    HEADER_REQUEST_ID,
    emit_http_log,
    normalize_path,
    resolve_request_id,
)
from .metrics import SearchMetrics
from .provider import QueryEmbeddingProvider, QueryTooLongError
from .repository import SearchRepository
from .reranker import RerankerProvider
from .service import SearchService, TenantInactiveError


MAX_DOCUMENT_IDS = 50
MAX_METADATA_KEYS = 20
MAX_METADATA_STRING_LEN = 256
MAX_METADATA_JSON_BYTES = 4096
_METADATA_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class _TenantQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tenant_id: UUID
    query: str
    document_ids: tuple[UUID, ...] | None = None
    min_score: float | None = Field(
        default=None, ge=0.0, le=1.0, allow_inf_nan=False
    )
    mode: Literal["semantic", "hybrid"] = "semantic"
    rerank: bool = False
    metadata_filter: dict[str, str | int | float | bool] | None = None

    @field_validator("metadata_filter", mode="before")
    @classmethod
    def validate_metadata_filter(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, dict) or not (1 <= len(value) <= MAX_METADATA_KEYS):
            raise ValueError("metadata_filter must be a non-empty object with at most 20 keys")
        for key, item in value.items():
            if not isinstance(key, str) or not _METADATA_KEY_RE.fullmatch(key):
                raise ValueError("invalid metadata key")
            if isinstance(item, bool):
                continue
            if isinstance(item, str):
                if len(item) > MAX_METADATA_STRING_LEN:
                    raise ValueError("metadata string exceeds max length")
                continue
            if isinstance(item, (int, float)):
                if not math.isfinite(item):
                    raise ValueError("metadata number must be finite")
                continue
            raise ValueError("metadata values must be scalar")
        encoded = json.dumps(value, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_METADATA_JSON_BYTES:
            raise ValueError("metadata_filter exceeds maximum size")
        return value

    @field_validator("mode", mode="before")
    @classmethod
    def default_mode_when_none(cls, value: Any) -> Any:
        if value is None:
            return "semantic"
        return value

    @field_validator("rerank", mode="before")
    @classmethod
    def default_rerank_when_none(cls, value: Any) -> Any:
        if value is None:
            return False
        return value

    @field_validator("tenant_id", mode="before")
    @classmethod
    def parse_tenant_id(cls, value: Any) -> Any:
        if isinstance(value, str):
            return UUID(value)
        return value

    @field_validator("query")
    @classmethod
    def query_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query must not be blank")
        return value

    @field_validator("document_ids", mode="before")
    @classmethod
    def parse_document_ids(cls, value: Any) -> tuple[UUID, ...] | None:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("document_ids must be a list")
        if len(value) < 1 or len(value) > MAX_DOCUMENT_IDS:
            raise ValueError("document_ids must contain between 1 and 50 items")
        seen: set[UUID] = set()
        ordered: list[UUID] = []
        for item in value:
            if isinstance(item, UUID):
                parsed = item
            elif isinstance(item, str):
                parsed = UUID(item.strip())
            else:
                raise ValueError("document_id must be a UUID string")
            if parsed not in seen:
                seen.add(parsed)
                ordered.append(parsed)
        return tuple(ordered)


class SearchRequest(_TenantQueryRequest):
    limit: int = Field(default=10, ge=1, le=50)


class AnswerRequest(_TenantQueryRequest):
    limit: int = Field(default=5, ge=1, le=10)
    stream: bool = False

    @field_validator("stream", mode="before")
    @classmethod
    def default_stream_when_none(cls, value: Any) -> Any:
        if value is None:
            return False
        return value


def _default_logger() -> logging.Logger:
    logger = logging.getLogger("search.http")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


def _handle_query_endpoint(
    service: Any,
    call: Any,
    build_response: Any,
) -> Any:
    if service is None:
        return JSONResponse(
            status_code=503,
            content={"error": "service_unavailable"},
        )
    try:
        result = call(service)
    except TenantInactiveError:
        return JSONResponse(
            status_code=404,
            content={"error": "tenant_inactive"},
        )
    except QueryTooLongError:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_request"},
        )
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"error": "service_unavailable"},
        )
    return build_response(result)


def create_app(
    settings: Settings,
    repository: SearchRepository,
    provider: QueryEmbeddingProvider | None,
    chat_provider: ChatCompletionProvider | None = None,
    metrics: SearchMetrics | None = None,
    logger: logging.Logger | None = None,
    reranker: RerankerProvider | None = None,
) -> FastAPI:
    active_metrics = metrics if metrics is not None else SearchMetrics()
    active_logger = logger if logger is not None else _default_logger()
    rerank_max_candidates = (
        settings.rerank.max_candidates
        if settings.rerank is not None
        else DEFAULT_RERANK_MAX_CANDIDATES
    )

    search_service = (
        SearchService(
            repository,
            provider,
            settings.embedding,
            reranker=reranker,
            rerank_max_candidates=rerank_max_candidates,
            metrics=active_metrics,
        )
        if provider is not None
        else None
    )
    answer_service = (
        AnswerService(
            search_service,
            chat_provider,
            settings.answer_context_chunks,
            metrics=active_metrics,
        )
        if search_service is not None and chat_provider is not None
        else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # Open the repository and chat provider if they have an "open" method, and ensure they are closed properly at the end of the lifespan.
        open_repo = getattr(repository, "open", None)
        if open_repo is not None:
            open_repo()
        try:
            yield
        finally:
            try:
                close_chat = getattr(chat_provider, "close", None)
                if close_chat is not None:
                    close_chat()
            finally:
                close_repo = getattr(repository, "close", None)
                if close_repo is not None:
                    close_repo()

    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def observability_middleware(request: Request, call_next: Any) -> Response:
        request_id = resolve_request_id(request.headers.get(HEADER_REQUEST_ID))
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_seconds = time.perf_counter() - started
        response.headers[HEADER_REQUEST_ID] = request_id

        normalized = normalize_path(request.url.path)
        if normalized != "/metrics":
            active_metrics.observe_http_request(
                request.method,
                normalized,
                response.status_code,
                elapsed_seconds,
            )
            emit_http_log(
                active_logger,
                request_id=request_id,
                method=request.method,
                path=normalized,
                status=response.status_code,
                duration_ms=elapsed_seconds * 1000.0,
            )
        return response

    @app.exception_handler(RequestValidationError)
    async def request_validation_error(
        _: Request, __: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_request"},
        )

    @app.post("/internal/search")
    def search(request: SearchRequest) -> Any:
        return _handle_query_endpoint(
            search_service,
            lambda svc: svc.search(
                request.tenant_id,
                request.query,
                request.limit,
                request.document_ids,
                request.min_score,
                request.mode,
                request.rerank,
                request.metadata_filter,
            ),
            lambda results: {"results": results},
        )

    @app.post("/internal/answer")
    def answer(request: AnswerRequest) -> Any:
        if request.stream:
            return _handle_query_endpoint(
                answer_service,
                lambda svc: svc.answer_stream(
                    request.tenant_id,
                    request.query,
                    request.limit,
                    request.document_ids,
                    request.min_score,
                    request.mode,
                    request.rerank,
                    request.metadata_filter,
                ),
                lambda events: StreamingResponse(
                    events,
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                ),
            )
        return _handle_query_endpoint(
            answer_service,
            lambda svc: svc.answer(
                request.tenant_id,
                request.query,
                request.limit,
                request.document_ids,
                request.min_score,
                request.mode,
                request.rerank,
                request.metadata_filter,
            ),
            lambda result: {
                "answer": result.answer,
                "citations": result.citations,
            },
        )

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", response_model=None)
    def ready() -> JSONResponse | dict[str, str]:
        if provider is None:
            return JSONResponse(
                status_code=503,
                content={"error": "not_ready"},
            )
        try:
            repository.ping()
        except Exception:
            return JSONResponse(
                status_code=503,
                content={"error": "not_ready"},
            )
        return {"status": "ready"}

    @app.get("/metrics")
    def metrics_endpoint() -> Response:
        return Response(
            content=active_metrics.render(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    return app
