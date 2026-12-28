"""Standardized API error envelope, domain exception mapping, and Request-ID middleware."""

from __future__ import annotations

import logging
import uuid
from typing import cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from backend.repositories.traces import ConflictError, InvalidCursorError, ResourceNotFoundError
from backend.security.api_keys import SecurityError
from backend.services.artifacts import (
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactStorageError,
)
from backend.services.otlp_translator import OTLPTranslationError

_logger = logging.getLogger("agentreplay.api")
_REQUEST_ID_HEADER = "X-Request-ID"


class ErrorBody(BaseModel):
    """Structured JSON error payload."""

    code: str
    message: str
    details: object | None = None
    request_id: str


class ErrorResponse(BaseModel):
    """Standard top-level API error envelope."""

    error: ErrorBody


class AgentReplayAPIError(Exception):
    """Explicit domain/API exception mapped to a deterministic JSON error envelope."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        details: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def get_request_id(request: Request) -> str:
    """Return the active request ID attached by middleware (or generate one defensively)."""
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing:
        return existing
    generated = str(uuid.uuid4())
    request.state.request_id = generated
    return generated


def error_json_response(
    *,
    request: Request,
    status_code: int,
    code: str,
    message: str,
    details: object | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build a JSONResponse conforming to ErrorResponse."""
    request_id = get_request_id(request)
    body = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            details=details,
            request_id=request_id,
        )
    )
    response_headers = dict(headers) if headers else {}
    response_headers.setdefault(_REQUEST_ID_HEADER, request_id)
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json"),
        headers=response_headers,
    )


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Assign a UUID request ID to every HTTP request and echo it via X-Request-ID."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get(_REQUEST_ID_HEADER)
        request_id = incoming.strip() if incoming and incoming.strip() else str(uuid.uuid4())
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers.setdefault(_REQUEST_ID_HEADER, request_id)
        return response


def _sanitize_validation_errors(errors: object) -> list[dict[str, object]]:
    """Strip raw secret/input values from Pydantic validation details."""
    if not isinstance(errors, list):
        return []
    sanitized: list[dict[str, object]] = []
    for err in errors:
        if not isinstance(err, dict):
            continue
        loc = list(err.get("loc", ()))
        entry: dict[str, object] = {
            "loc": loc,
            "msg": str(err.get("msg", "Invalid input")),
            "type": str(err.get("type", "value_error")),
        }
        sanitized.append(entry)
    return sanitized


def register_exception_handlers(app: FastAPI) -> None:
    """Register consistent global exception handlers producing ErrorResponse payloads."""

    @app.exception_handler(AgentReplayAPIError)
    async def handle_api_error(request: Request, exc: AgentReplayAPIError) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
            headers=exc.headers,
        )

    @app.exception_handler(SecurityError)
    async def handle_security_error(request: Request, exc: SecurityError) -> JSONResponse:
        headers: dict[str, str] | None = (
            {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        )
        return error_json_response(
            request=request,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            headers=headers,
        )

    @app.exception_handler(ResourceNotFoundError)
    async def handle_not_found(request: Request, exc: ResourceNotFoundError) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=404,
            code=exc.code,
            message=exc.message,
        )

    @app.exception_handler(ConflictError)
    async def handle_conflict(request: Request, exc: ConflictError) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=409,
            code=exc.code,
            message=exc.message,
        )

    @app.exception_handler(InvalidCursorError)
    async def handle_invalid_cursor(request: Request, exc: InvalidCursorError) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=422,
            code=exc.code,
            message=exc.message,
        )

    @app.exception_handler(ArtifactNotFoundError)
    async def handle_artifact_not_found(
        request: Request,
        exc: ArtifactNotFoundError,
    ) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=404,
            code=exc.code,
            message=exc.message,
        )

    @app.exception_handler(ArtifactIntegrityError)
    async def handle_artifact_integrity_error(
        request: Request,
        exc: ArtifactIntegrityError,
    ) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=502,
            code=exc.code,
            message=exc.message,
        )

    @app.exception_handler(ArtifactStorageError)
    async def handle_artifact_storage_error(
        request: Request,
        exc: ArtifactStorageError,
    ) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=503,
            code=exc.code,
            message=exc.message,
        )

    @app.exception_handler(OTLPTranslationError)
    async def handle_otlp_error(request: Request, exc: OTLPTranslationError) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=422,
            code="invalid_otlp_payload",
            message=str(exc),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=422,
            code="validation_error",
            message="Request payload validation failed.",
            details=_sanitize_validation_errors(list(exc.errors())),
        )

    @app.exception_handler(ValidationError)
    async def handle_pydantic_validation_error(
        request: Request,
        exc: ValidationError,
    ) -> JSONResponse:
        return error_json_response(
            request=request,
            status_code=422,
            code="validation_error",
            message="Contract payload validation failed.",
            details=_sanitize_validation_errors(cast(object, exc.errors())),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        code_map = {
            400: "bad_request",
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
            415: "unsupported_media_type",
            422: "validation_error",
            429: "rate_limited",
        }
        detail_text = exc.detail if isinstance(exc.detail, str) else "HTTP request failed."
        headers = dict(exc.headers) if exc.headers else None
        return error_json_response(
            request=request,
            status_code=exc.status_code,
            code=code_map.get(exc.status_code, "http_error"),
            message=detail_text,
            headers=headers,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        request_id = get_request_id(request)
        _logger.exception("Unhandled API exception request_id=%s", request_id, exc_info=exc)
        return error_json_response(
            request=request,
            status_code=500,
            code="internal_server_error",
            message="An unexpected internal error occurred.",
        )
