"""Request correlation ID context, validation, and HTTP lifecycle logging middleware."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from contextvars import ContextVar
from uuid import uuid4

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from backend.app.config import BackendSettings

MAX_REQUEST_ID_LENGTH = 64
_VALID_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

_HEALTH_PROBE_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/health",
        "/api/v1/health/live",
        "/api/v1/health/ready",
    }
)

_request_id_ctx: ContextVar[str | None] = ContextVar(
    "pipecraft_request_id", default=None
)

logger = logging.getLogger(__name__)


def get_request_id() -> str | None:
    """Return the active request correlation ID for the current execution context."""
    return _request_id_ctx.get()


def is_valid_request_id(value: str | None) -> bool:
    """Return True only when ``value`` is a bounded, log-safe request identifier."""
    if not value or len(value) > MAX_REQUEST_ID_LENGTH:
        return False
    return _VALID_REQUEST_ID_RE.fullmatch(value) is not None


def resolve_request_id(raw_header: str | None) -> str:
    """Validate incoming request ID or generate a fresh cryptographically random UUID hex."""
    if is_valid_request_id(raw_header):
        assert raw_header is not None
        return raw_header
    return uuid4().hex


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Attach validated X-Request-ID correlation and emit structured HTTP logs."""

    def __init__(self, app: ASGIApp, settings: BackendSettings) -> None:
        super().__init__(app)
        self._settings = settings
        self._header_name = settings.request_id_header

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        request_id = resolve_request_id(request.headers.get(self._header_name))
        token = _request_id_ctx.set(request_id)
        request.state.request_id = request_id
        start = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception as exc:
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            if self._settings.request_logging_enabled:
                logger.error(
                    "HTTP request failed with unhandled exception",
                    extra={
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": 500,
                        "duration_ms": duration_ms,
                    },
                    exc_info=exc,
                )
            raise
        else:
            response.headers[self._header_name] = request_id
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            if self._settings.request_logging_enabled:
                self._log_response(request.method, request.url.path, response.status_code, duration_ms)
            return response
        finally:
            _request_id_ctx.reset(token)

    def _log_response(
        self,
        method: str,
        path: str,
        status_code: int,
        duration_ms: float,
    ) -> None:
        is_health_probe = path in _HEALTH_PROBE_PATHS
        if is_health_probe and not self._settings.health_probe_log_enabled and status_code < 400:
            logger.debug(
                "HTTP health probe completed",
                extra={
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
            return

        extra = {
            "method": method,
            "path": path,
            "status_code": status_code,
            "duration_ms": duration_ms,
        }
        if status_code >= 500:
            logger.error("HTTP request failed", extra=extra)
        elif status_code >= 400:
            logger.warning("HTTP request rejected", extra=extra)
        else:
            logger.info("HTTP request completed", extra=extra)
