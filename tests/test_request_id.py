"""Tests for Phase 4G-3 request ID correlation, validation, and concurrency."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
from fastapi import APIRouter
from fastapi.testclient import TestClient

from backend.app.config import BackendSettings
from backend.app.dependencies import get_platform_repo, get_settings_dep
from backend.app.main import create_app
from backend.app.middleware.request_id import (
    get_request_id,
    is_valid_request_id,
)
from backend.app.repositories.platform_repo import InMemoryPlatformRepository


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
        "rate_limit_auth_requests": 2,
        "log_format": "json",
        "log_level": "INFO",
    }
    defaults.update(overrides)
    return BackendSettings(**defaults)  # type: ignore[arg-type]


def _make_app(tmp_path: Path, settings: BackendSettings):
    repo = InMemoryPlatformRepository()
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo
    return app


def test_missing_and_valid_incoming_request_id(tmp_path: Path) -> None:
    app = _make_app(tmp_path, _make_settings(tmp_path))
    client = TestClient(app)

    r_missing = client.get("/api/v1/health/live")
    assert r_missing.status_code == 200
    generated = r_missing.headers.get("X-Request-ID")
    assert generated is not None
    assert is_valid_request_id(generated)
    assert get_request_id() is None  # reset after request

    r_valid = client.get(
        "/api/v1/health/live",
        headers={"X-Request-ID": "req-client_2026.01"},
    )
    assert r_valid.status_code == 200
    assert r_valid.headers.get("X-Request-ID") == "req-client_2026.01"
    assert get_request_id() is None


def test_malformed_overlong_and_newline_injection_request_ids_replaced(
    tmp_path: Path,
) -> None:
    app = _make_app(tmp_path, _make_settings(tmp_path))
    client = TestClient(app)

    unsafe_values = [
        "short",  # < 8 chars
        "bad id with spaces",
        "a" * 65,  # > 64 chars
        "valid-id-123\nINFO forged-log",
        "valid-id-123\r\nX-Injected: 1",
        "<script>alert(1)</script>",
    ]
    for bad in unsafe_values:
        # httpx rejects raw \r/\n in headers client-side, so test validator directly too
        assert not is_valid_request_id(bad)
        if "\n" not in bad and "\r" not in bad:
            res = client.get("/api/v1/health/live", headers={"X-Request-ID": bad})
            echoed = res.headers.get("X-Request-ID")
            assert echoed is not None
            assert echoed != bad
            assert is_valid_request_id(echoed)


def test_error_and_429_responses_include_request_id_and_cors(tmp_path: Path) -> None:
    app = _make_app(tmp_path, _make_settings(tmp_path, rate_limit_auth_requests=1))

    test_router = APIRouter()

    @test_router.get("/api/v1/test-boom")
    def boom() -> None:
        raise RuntimeError("boom")

    app.include_router(test_router)
    client = TestClient(app, raise_server_exceptions=False)

    # 401 unauthorized response
    r_401 = client.get(
        "/api/v1/projects",
        headers={"X-Request-ID": "req-auth-err-01"},
    )
    assert r_401.status_code == 401
    assert r_401.headers.get("X-Request-ID") == "req-auth-err-01"

    # 500 unhandled exception response
    r_500 = client.get(
        "/api/v1/test-boom",
        headers={"X-Request-ID": "req-boom-err-02"},
    )
    assert r_500.status_code == 500
    assert r_500.headers.get("X-Request-ID") == "req-boom-err-02"
    assert get_request_id() is None

    # 429 rate-limit response includes X-Request-ID and CORS expose header
    first = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "Password123!"},
    )
    assert first.status_code == 401
    r_429 = client.post(
        "/api/v1/auth/login",
        headers={
            "X-Request-ID": "req-ratelimit-03",
            "Origin": "http://localhost:5173",
        },
        json={"email": "nobody@example.com", "password": "Password123!"},
    )
    assert r_429.status_code == 429
    assert r_429.headers.get("X-Request-ID") == "req-ratelimit-03"
    assert r_429.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert "X-Request-ID" in r_429.headers.get("access-control-expose-headers", "")


def test_concurrent_requests_do_not_leak_request_ids(tmp_path: Path) -> None:
    app = _make_app(tmp_path, _make_settings(tmp_path))

    async_router = APIRouter()

    @async_router.get("/api/v1/test-ctx/{delay_ms}")
    async def check_ctx(delay_ms: int) -> dict[str, str | None]:
        before = get_request_id()
        await asyncio.sleep(delay_ms / 1000.0)
        after = get_request_id()
        return {"before": before, "after": after}

    app.include_router(async_router)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            r1, r2 = await asyncio.gather(
                ac.get("/api/v1/test-ctx/30", headers={"X-Request-ID": "req-concurrent-A"}),
                ac.get("/api/v1/test-ctx/5", headers={"X-Request-ID": "req-concurrent-B"}),
            )
        assert r1.json() == {"before": "req-concurrent-A", "after": "req-concurrent-A"}
        assert r2.json() == {"before": "req-concurrent-B", "after": "req-concurrent-B"}
        assert r1.headers["X-Request-ID"] == "req-concurrent-A"
        assert r2.headers["X-Request-ID"] == "req-concurrent-B"

    asyncio.run(_run())
    assert get_request_id() is None
