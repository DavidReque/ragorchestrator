from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .answer import AnswerService
from .config import Settings
from .llm import ChatCompletionProvider
from .provider import QueryEmbeddingProvider, QueryTooLongError
from .repository import SearchRepository
from .service import SearchService, TenantInactiveError


class _TenantQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tenant_id: UUID
    query: str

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


class SearchRequest(_TenantQueryRequest):
    limit: int = Field(default=10, ge=1, le=50)


class AnswerRequest(_TenantQueryRequest):
    limit: int = Field(default=5, ge=1, le=10)


def create_app(
    settings: Settings,
    repository: SearchRepository,
    provider: QueryEmbeddingProvider | None,
    chat_provider: ChatCompletionProvider | None = None,
) -> FastAPI:
    search_service = (
        SearchService(repository, provider, settings.embedding)
        if provider is not None
        else None
    )
    answer_service = (
        AnswerService(
            search_service,
            chat_provider,
            settings.answer_context_chunks,
        )
        if search_service is not None and chat_provider is not None
        else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        close = getattr(chat_provider, "close", None)
        if close is not None:
            close()

    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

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
        if search_service is None:
            return JSONResponse(
                status_code=503,
                content={"error": "service_unavailable"},
            )
        try:
            results = search_service.search(
                request.tenant_id, request.query, request.limit
            )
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
        return {"results": results}

    @app.post("/internal/answer")
    def answer(request: AnswerRequest) -> Any:
        if answer_service is None:
            return JSONResponse(
                status_code=503,
                content={"error": "service_unavailable"},
            )
        try:
            result = answer_service.answer(
                request.tenant_id, request.query, request.limit
            )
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
        return {"answer": result.answer, "citations": result.citations}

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

    return app
