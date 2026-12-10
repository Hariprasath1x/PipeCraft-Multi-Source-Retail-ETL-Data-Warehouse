"""Tests for Phase 4G-3 structured JSON logging, redaction, and CLI compatibility."""

from __future__ import annotations

import io
import json
import logging
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter
from fastapi.testclient import TestClient

from backend.app.config import BackendSettings
from backend.app.dependencies import get_platform_repo, get_settings_dep
from backend.app.logging_config import (
    REDACTED,
    JsonLogFormatter,
    configure_backend_logging,
    sanitize_string,
    sanitize_value,
)
from backend.app.main import create_app
from backend.app.repositories.platform_repo import InMemoryPlatformRepository
from src.utils.logger import get_logger as get_cli_logger


def _make_settings(tmp_path: Path, **overrides: object) -> BackendSettings:
    defaults: dict[str, object] = {
        "jwt_secret_key": "a" * 32,
        "jwt_algorithm": "HS256",
        "jwt_expire_minutes": 60,
        "cors_origins": ("http://localhost:5173",),
        "storage_backend": "local",
        "local_storage_dir": tmp_path / "uploads",
        "max_upload_size_bytes": 1024 * 1024,
        "platform_persistence": "memory",
        "app_env": "development",
        "rate_limit_enabled": True,
        "rate_limit_auth_requests": 1,
        "log_format": "json",
        "log_level": "INFO",
        "request_logging_enabled": True,
        "health_probe_log_enabled": False,
    }
    defaults.update(overrides)
    return BackendSettings(**defaults)  # type: ignore[arg-type]


def _parse_json_lines(buf: io.StringIO) -> list[dict]:
    lines = [line for line in buf.getvalue().splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def test_json_logging_schema_utc_and_no_duplicate_handlers(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    buf = io.StringIO()
    logger = configure_backend_logging(settings, stream=buf)
    # Calling configure_backend_logging repeatedly must not duplicate handlers
    logger = configure_backend_logging(settings, stream=buf)
    backend_handlers = [
        h for h in logger.handlers if getattr(h, "_pipecraft_backend_handler", False)
    ]
    assert len(backend_handlers) == 1

    child_logger = logging.getLogger("backend.app.test_child")
    child_logger.info("hello structured world")

    records = _parse_json_lines(buf)
    assert len(records) == 1
    rec = records[0]
    for required in (
        "timestamp",
        "level",
        "logger",
        "message",
        "request_id",
        "module",
        "function",
        "line",
        "service",
    ):
        assert required in rec

    parsed_ts = datetime.fromisoformat(rec["timestamp"])
    assert parsed_ts.utcoffset() is not None
    assert parsed_ts.utcoffset().total_seconds() == 0
    assert rec["level"] == "INFO"
    assert rec["message"] == "hello structured world"
    assert rec["request_id"] is None


def test_json_logging_serialization_failure_does_not_crash() -> None:
    class _BrokenObj:
        def __repr__(self) -> str:
            raise RuntimeError("cannot repr")

    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="backend.app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="safe msg",
        args=(),
        exc_info=None,
    )
    record.extra = {"bad": _BrokenObj()}
    # Must return valid JSON instead of raising
    output = formatter.format(record)
    parsed = json.loads(output)
    assert parsed["level"] == "INFO"


def test_sensitive_data_redaction_and_non_mutation() -> None:
    original = {
        "Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig12345",
        "user": {
            "email": "alice@example.com",
            "password": "MySecretPassword!",
            "password_confirm": "MySecretPassword!",
        },
        "items": [
            {"upload_token": "tok_abc123", "status": "ok"},
            {"db_password": "pg_secret_password"},
        ],
        "dsn": "postgresql+psycopg://admin:supersecret@db.internal:5432/pipecraft",
    }
    redacted = sanitize_value(original)

    # Original dictionary must not be mutated
    assert original["user"]["password"] == "MySecretPassword!"
    assert redacted["Authorization"] == REDACTED
    assert redacted["user"]["password"] == REDACTED
    assert redacted["user"]["password_confirm"] == REDACTED
    assert redacted["user"]["email"] == "alice@example.com"
    assert redacted["items"][0]["upload_token"] == REDACTED
    assert redacted["items"][0]["status"] == "ok"
    assert redacted["items"][1]["db_password"] == REDACTED
    assert redacted["dsn"] == REDACTED

    # String redaction: URL creds, Bearer, JWT, key=value, and newline injection
    raw = (
        "Failed connecting postgresql+psycopg://svc:DbPass99@rds:5432/db "
        "with Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig12345 "
        "and api_key=sk_live_12345\nINFO forged-line"
    )
    cleaned = sanitize_string(raw)
    assert "DbPass99" not in cleaned
    assert "sig12345" not in cleaned
    assert "sk_live_12345" not in cleaned
    assert "\n" not in cleaned
    assert "\\n" in cleaned
    assert "rds:5432/db" in cleaned


def test_http_request_logging_levels_query_omission_and_health_suppression(
    tmp_path: Path,
) -> None:
    settings = _make_settings(
        tmp_path,
        rate_limit_auth_requests=1,
        health_probe_log_enabled=False,
    )
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: InMemoryPlatformRepository()

    boom_router = APIRouter()

    @boom_router.get("/api/v1/test-fail")
    def fail_route() -> None:
        raise ValueError("postgresql+psycopg://u:SecretDBPass@host:5432/db")

    app.include_router(boom_router)

    buf = io.StringIO()
    configure_backend_logging(settings, stream=buf)
    client = TestClient(app, raise_server_exceptions=False)

    # 1. Health probes are suppressed at INFO when health_probe_log_enabled=False
    assert client.get("/api/v1/health/live").status_code == 200
    assert client.get("/api/v1/health/ready").status_code == 200
    assert _parse_json_lines(buf) == []

    # 2. Normal request with query params & sensitive body: path logged without query/body
    r_login = client.post(
        "/api/v1/auth/login?secret=query_secret_value",
        headers={"X-Request-ID": "req-http-log-01"},
        json={"email": "nobody@example.com", "password": "BodyPassword999!"},
    )
    assert r_login.status_code == 401

    # 3. 429 rate-limit logged at WARNING
    r_429 = client.post(
        "/api/v1/auth/login",
        headers={"X-Request-ID": "req-http-log-02"},
        json={"email": "nobody@example.com", "password": "BodyPassword999!"},
    )
    assert r_429.status_code == 429

    # 4. 500 exception logged at ERROR with redacted DSN
    r_500 = client.get(
        "/api/v1/test-fail",
        headers={"X-Request-ID": "req-http-log-03"},
    )
    assert r_500.status_code == 500

    logs = _parse_json_lines(buf)
    raw_text = buf.getvalue()
    assert "query_secret_value" not in raw_text
    assert "BodyPassword999!" not in raw_text
    assert "SecretDBPass" not in raw_text

    by_req = [r for r in logs if r.get("request_id") == "req-http-log-01"]
    assert len(by_req) == 1
    assert by_req[0]["level"] == "WARNING"
    assert by_req[0]["method"] == "POST"
    assert by_req[0]["path"] == "/api/v1/auth/login"
    assert by_req[0]["status_code"] == 401
    assert isinstance(by_req[0]["duration_ms"], float)

    by_429 = [r for r in logs if r.get("request_id") == "req-http-log-02"]
    assert len(by_429) == 1
    assert by_429[0]["level"] == "WARNING"
    assert by_429[0]["status_code"] == 429

    by_500 = [r for r in logs if r.get("request_id") == "req-http-log-03"]
    assert any(r["level"] == "ERROR" and "exception" in r for r in by_500)


def test_cli_logging_remains_human_readable_text(tmp_path: Path, capsys) -> None:
    # Configure backend JSON logging first
    configure_backend_logging(_make_settings(tmp_path, log_format="json"))

    cli_logger = get_cli_logger(
        "src.test_cli_compat",
        level="INFO",
        log_dir=tmp_path / "cli_logs",
        log_filename="cli.log",
    )
    cli_logger.info("CLI batch step completed: rows=42")

    captured = capsys.readouterr().out.strip()
    assert "CLI batch step completed: rows=42" in captured
    assert "| INFO     | src.test_cli_compat |" in captured
    # Must NOT be JSON
    assert not captured.startswith("{")
