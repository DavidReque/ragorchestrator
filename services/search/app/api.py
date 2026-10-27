from typing import Any
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import Settings
from .provider import QueryEmbeddingProvider, QueryTooLongError
from .repository import SearchRepository
from .service import SearchService, TenantInactiveError


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tenant_id: UUID
    query: str
    limit: int = Field(default=10, ge=1, le=50)

    @field_validator("query")
    @classmethod
    def query_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query must not be blank")
        return value


def create_app(
    settings: Settings,
    repository: SearchRepository,
    provider: QueryEmbeddingProvider | None,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    service = (
        SearchService(repository, provider, settings.embedding)
        if provider is not None
        else None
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
        if service is None:
            return JSONResponse(
                status_code=503,
                content={"error": "service_unavailable"},
            )
        try:
            results = service.search(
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

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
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
