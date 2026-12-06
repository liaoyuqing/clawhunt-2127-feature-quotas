"""Error envelope shared by every endpoint."""
from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from app.core.request_context import get_request_id


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.headers = headers or {}


async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    body: dict[str, Any] = {
        "code": exc.code,
        "message": exc.message,
        "request_id": get_request_id(),
    }
    # 429 keeps reset_at at the top level, as required by the ticket.
    if "reset_at" in exc.details:
        body["reset_at"] = exc.details["reset_at"]
    if exc.details:
        body["detail"] = exc.details
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers or None)


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={
            "code": "INTERNAL_ERROR",
            "message": "unexpected server error",
            "request_id": get_request_id(),
        },
    )
