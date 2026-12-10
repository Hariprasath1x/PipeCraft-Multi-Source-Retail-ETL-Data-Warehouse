"""Tests for Phase 4G-2 liveness, persistence-aware readiness, and degraded startup."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from backend.app.config import BackendSettings
from backend.app.dependencies import get_platform_repo, get_settings_dep
from backend.app.main import create_app
from backend.app.repositories.platform_repo import InMemoryPlatformRepository
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository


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
        "rate_limit_read_requests": 1,
    }
    defaults.update(overrides)
    return BackendSettings(**defaults)  # type: ignore[arg-type]


def _mock_schema_engine(
    *,
    db_ok: int = 1,
    has_m03: bool = True,
    has_m04: bool = True,
    has_m05: bool = True,
) -> MagicMock:
    row = SimpleNamespace(
        db_ok=db_ok,
        has_m03=has_m03,
        has_m04=has_m04,
        has_m05=has_m05,
    )
    conn = MagicMock()
    conn.execute.return_value.one.return_value = row
    ctx = MagicMock()
    ctx.__enter__.return_value = conn
    ctx.__exit__.return_value = False
    engine = MagicMock()
    engine.begin.return_value = ctx
    return engine


# ---------------------------------------------------------------------------
# 1. Liveness & Backward-Compatible /health
# ---------------------------------------------------------------------------


def test_liveness_and_legacy_health_succeed_without_db(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, platform_persistence="postgres")
    failing_repo = MagicMock(spec=SqlAlchemyPlatformRepository)
    failing_repo.verify_schema_ready.side_effect = RuntimeError("DB is down")

    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: failing_repo

    client = TestClient(app)
    live = client.get("/api/v1/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "alive"

    legacy = client.get("/api/v1/health")
    assert legacy.status_code == 200
    assert legacy.json()["status"] == "ok"

    failing_repo.verify_schema_ready.assert_not_called()


# ---------------------------------------------------------------------------
# 2. Memory Mode Readiness
# ---------------------------------------------------------------------------


def test_memory_readiness_returns_200_without_db_check(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, platform_persistence="memory")
    repo = MagicMock(spec=InMemoryPlatformRepository)

    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo

    client = TestClient(app)
    res = client.get("/api/v1/health/ready")
    assert res.status_code == 200
    assert res.json()["status"] == "ready"
    assert res.json()["persistence"] == "memory"
    repo.verify_schema_ready.assert_not_called()


# ---------------------------------------------------------------------------
# 3. PostgreSQL Readiness (Real pipecraft_test + Missing Migration Cases)
# ---------------------------------------------------------------------------


def test_postgres_readiness_returns_200_on_valid_test_db(
    tmp_path: Path, test_db_engine
) -> None:
    settings = _make_settings(tmp_path, platform_persistence="postgres")
    repo = SqlAlchemyPlatformRepository(test_db_engine)

    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo

    client = TestClient(app)
    res = client.get("/api/v1/health/ready")
    assert res.status_code == 200
    assert res.json() == {
        "status": "ready",
        "persistence": "postgres",
        "service": "pipecraft-api",
    }


def test_postgres_readiness_returns_503_when_db_unreachable(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, platform_persistence="postgres")
    bad_engine = create_engine(
        "postgresql+psycopg://postgres:secret_pw@127.0.0.1:59999/nonexistent",
        connect_args={"connect_timeout": 1},
    )
    try:
        repo = SqlAlchemyPlatformRepository(bad_engine)
        app = create_app(settings_override=settings)
        app.dependency_overrides[get_settings_dep] = lambda: settings
        app.dependency_overrides[get_platform_repo] = lambda: repo

        client = TestClient(app)
        res = client.get("/api/v1/health/ready")
        assert res.status_code == 503
        body = res.json()
        assert body["status"] == "not_ready"
        assert body["persistence"] == "postgres"
        assert "secret_pw" not in res.text
        assert "postgresql+psycopg" not in res.text
    finally:
        bad_engine.dispose()


@pytest.mark.parametrize(
    ("flags", "expected_msg"),
    [
        ({"has_m03": False, "has_m04": False, "has_m05": False}, "migration 03"),
        ({"has_m03": True, "has_m04": False, "has_m05": True}, "migration 04"),
        ({"has_m03": True, "has_m04": True, "has_m05": False}, "migration 05"),
    ],
)
def test_postgres_readiness_returns_503_when_migrations_missing(
    tmp_path: Path, flags: dict[str, bool], expected_msg: str
) -> None:
    engine = _mock_schema_engine(**flags)
    repo = SqlAlchemyPlatformRepository(engine)

    with pytest.raises(RuntimeError, match=expected_msg):
        repo.verify_schema_ready()

    settings = _make_settings(tmp_path, platform_persistence="postgres")
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo

    client = TestClient(app)
    res = client.get("/api/v1/health/ready")
    assert res.status_code == 503
    assert res.json()["status"] == "not_ready"
    assert "03" not in res.text and "04" not in res.text and "05" not in res.text


def test_postgres_readiness_hides_unexpected_error_details(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, platform_persistence="postgres")
    repo = MagicMock(spec=SqlAlchemyPlatformRepository)
    repo.verify_schema_ready.side_effect = ValueError(
        "postgresql+psycopg://admin:topsecret@rds.internal:5432/pipecraft"
    )

    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo

    client = TestClient(app)
    res = client.get("/api/v1/health/ready")
    assert res.status_code == 503
    assert res.json() == {
        "status": "not_ready",
        "persistence": "postgres",
        "service": "pipecraft-api",
    }
    assert "topsecret" not in res.text
    assert "rds.internal" not in res.text


# ---------------------------------------------------------------------------
# 4. Degraded Startup, Recovery, Worker Independence & Rate-Limit Exemption
# ---------------------------------------------------------------------------


def test_degraded_startup_and_automatic_readiness_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, test_db_engine
) -> None:
    settings = _make_settings(tmp_path, platform_persistence="postgres")

    # Simulate PostgreSQL being down during FastAPI lifespan startup
    down_repo = MagicMock(spec=SqlAlchemyPlatformRepository)
    down_repo.verify_schema_ready.side_effect = RuntimeError("DB starting up")
    monkeypatch.setattr(
        "backend.app.main._singleton_postgres_repo", lambda: down_repo
    )

    state = {"healthy": False}
    healthy_repo = SqlAlchemyPlatformRepository(test_db_engine)

    class _RecoveringRepo:
        def verify_schema_ready(self) -> None:
            if not state["healthy"]:
                raise RuntimeError("DB still down")
            healthy_repo.verify_schema_ready()

    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: _RecoveringRepo()

    with TestClient(app) as client:
        # Liveness stays 200 while readiness is 503
        assert client.get("/api/v1/health/live").status_code == 200
        assert client.get("/api/v1/health/ready").status_code == 503

        # DB recovers -> readiness automatically returns 200 (no worker needed)
        state["healthy"] = True
        assert client.get("/api/v1/health/ready").status_code == 200


def test_health_endpoints_exempt_from_rate_limiting(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        platform_persistence="memory",
        rate_limit_enabled=True,
        rate_limit_read_requests=1,
    )
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: InMemoryPlatformRepository()

    client = TestClient(app)
    for _ in range(5):
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/health/live").status_code == 200
        assert client.get("/api/v1/health/ready").status_code == 200
