"""FastAPI application factory for the feature-quota gateway."""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api import events, inference, quotas
from app.core.errors import ApiError, api_error_handler, unhandled_error_handler
from app.core.request_context import get_request_id, set_request_id

REQUEST_ID_HEADER = "X-Request-Id"


def _validation_error_details(exc: RequestValidationError) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for error in exc.errors():
        details.append(
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": error.get("msg", "invalid value"),
                "type": error.get("type", "value_error"),
            }
        )
    return details


def create_app() -> FastAPI:
    app = FastAPI(
        title="Membership-space feature quota gateway",
        version="1.0.0",
        description="Per-feature day/month token quotas with atomic Redis reservations.",
    )

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        request_id = request.headers.get(REQUEST_ID_HEADER) or f"req_{uuid.uuid4().hex[:16]}"
        set_request_id(request_id)
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = get_request_id()
        return response

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        return await api_error_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "code": "VALIDATION_ERROR",
                "message": "request payload failed validation",
                "request_id": get_request_id(),
                "detail": _validation_error_details(exc),
            },
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        return await unhandled_error_handler(request, exc)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(quotas.router)
    app.include_router(inference.router)
    app.include_router(events.router)
    return app


app = create_app()
