"""Structured JSON logging and centralized sensitive-data redaction for FastAPI."""

from __future__ import annotations

import json
import logging
import re
import sys
import traceback
from datetime import datetime, timezone
from typing import Any

from backend.app.config import BackendSettings
from backend.app.middleware.request_id import get_request_id

REDACTED = "[REDACTED]"

SENSITIVE_KEY_NAMES: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "password_confirm",
        "confirm_password",
        "authorization",
        "bearer",
        "jwt",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "upload_token",
        "api_key",
        "apikey",
        "secret",
        "secret_key",
        "jwt_secret_key",
        "db_password",
        "database_url",
        "connection_string",
        "dsn",
        "cookie",
        "set-cookie",
        "set_cookie",
        "session",
        "session_id",
        "private_key",
        "client_secret",
        "aws_secret_access_key",
    }
)

_URL_CREDS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://[^:/\s@]+:)([^@\s]+)(@)")
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|secret_key|jwt_secret_key|api_key|apikey|token|access_token|refresh_token|upload_token|db_password|dsn|authorization)\s*([=:])\s*([^\s,;'\"]+)"
)


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    if normalized in SENSITIVE_KEY_NAMES:
        return True
    return any(
        marker in normalized
        for marker in ("password", "secret", "token", "authorization", "api_key", "cookie")
    )


def sanitize_string(value: str) -> str:
    """Redact credentials/tokens and neutralize newline log-injection characters."""
    cleaned = _URL_CREDS_RE.sub(rf"\1{REDACTED}\3", value)
    cleaned = _BEARER_RE.sub(rf"\1{REDACTED}", cleaned)
    cleaned = _JWT_RE.sub(REDACTED, cleaned)
    cleaned = _KV_SECRET_RE.sub(rf"\1\2{REDACTED}", cleaned)
    cleaned = cleaned.replace("\r", "\\r").replace("\n", "\\n")
    return cleaned


def sanitize_value(value: Any, *, _depth: int = 0) -> Any:
    """Non-destructively redact sensitive keys and strings inside nested structures."""
    if _depth > 10:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = sanitize_string(str(k))
            if _is_sensitive_key(str(k)):
                sanitized[key_str] = REDACTED
            else:
                sanitized[key_str] = sanitize_value(v, _depth=_depth + 1)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [sanitize_value(item, _depth=_depth + 1) for item in value]
    if isinstance(value, str):
        return sanitize_string(value)
    return value


def _sanitize_exception(exc_info: tuple[Any, Any, Any]) -> dict[str, Any]:
    exc_type, exc_value, exc_tb = exc_info
    type_name = exc_type.__name__ if exc_type is not None else "Exception"
    raw_msg = str(exc_value) if exc_value is not None else ""
    frames = traceback.format_tb(exc_tb, limit=10) if exc_tb is not None else []
    sanitized_tb = sanitize_string("".join(frames))
    return {
        "type": type_name,
        "message": sanitize_string(raw_msg)[:500],
        "traceback": sanitized_tb[:2000] if sanitized_tb else None,
    }


class RequestContextFilter(logging.Filter):
    """Inject the current request_id from ContextVar onto every backend log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id") or record.request_id is None:
            record.request_id = get_request_id()
        return True


class JsonLogFormatter(logging.Formatter):
    """Single-line UTC JSON log formatter with redaction and serialization fallback."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        payload: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize_string(record.getMessage()),
            "request_id": getattr(record, "request_id", None),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
            "service": "pipecraft-api",
        }

        for field in ("method", "path", "status_code", "duration_ms"):
            val = getattr(record, field, None)
            if val is not None:
                payload[field] = sanitize_value(val)

        extra_data = getattr(record, "extra", None)
        if isinstance(extra_data, dict):
            payload["extra"] = sanitize_value(extra_data)

        if record.exc_info and record.exc_info[0] is not None:
            payload["exception"] = _sanitize_exception(record.exc_info)

        try:
            return json.dumps(payload, default=str, ensure_ascii=False)
        except Exception:
            fallback = {
                "timestamp": timestamp,
                "level": record.levelname,
                "logger": record.name,
                "message": "[LOG_SERIALIZATION_ERROR]",
                "request_id": getattr(record, "request_id", None),
                "module": record.module,
                "function": record.funcName,
                "line": record.lineno,
                "service": "pipecraft-api",
            }
            return json.dumps(fallback)


class SanitizedTextFormatter(logging.Formatter):
    """Plain-text formatter with redaction for local API text mode."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        req_id = getattr(record, "request_id", None) or "-"
        msg = sanitize_string(record.getMessage())
        line = f"{ts} | {record.levelname:<8} | {record.name} | req={req_id} | {msg}"
        if record.exc_info and record.exc_info[0] is not None:
            exc_info = _sanitize_exception(record.exc_info)
            line = f"{line} | {exc_info['type']}: {exc_info['message']}"
        return line


def configure_backend_logging(
    settings: BackendSettings,
    stream: Any | None = None,
) -> logging.Logger:
    """Configure the ``backend.app`` logger hierarchy idempotently without touching CLI loggers."""
    backend_logger = logging.getLogger("backend.app")
    numeric_level = getattr(logging, settings.log_level, logging.INFO)
    backend_logger.setLevel(numeric_level)
    backend_logger.propagate = False

    formatter: logging.Formatter = (
        JsonLogFormatter()
        if settings.log_format == "json"
        else SanitizedTextFormatter()
    )

    existing_handler: logging.Handler | None = None
    for handler in backend_logger.handlers:
        if getattr(handler, "_pipecraft_backend_handler", False):
            existing_handler = handler
            break

    if existing_handler is not None:
        existing_handler.setLevel(numeric_level)
        existing_handler.setFormatter(formatter)
        if stream is not None and isinstance(existing_handler, logging.StreamHandler):
            existing_handler.setStream(stream)
        return backend_logger

    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setLevel(numeric_level)
    handler.setFormatter(formatter)
    handler.addFilter(RequestContextFilter())
    setattr(handler, "_pipecraft_backend_handler", True)
    backend_logger.addHandler(handler)
    return backend_logger
