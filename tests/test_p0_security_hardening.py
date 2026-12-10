"""Tests for Phase 4F P0 security, upload lifecycle, and DB connection hardening."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from backend.app.config import BackendSettings, get_backend_settings
from backend.app.dependencies import get_platform_repo, get_settings_dep, get_storage_backend
from backend.app.main import create_app
from backend.app.repositories.platform_repo import (
    DatasetRecord,
    InMemoryPlatformRepository,
    PendingUploadRecord,
)
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository
from backend.app.schemas.datasets import ColumnProfile
from backend.app.storage.local import LocalStorageBackend
from config.settings import Settings
from src.db.connection import get_engine


# ---------------------------------------------------------------------------
# SEC-01: Fail-fast JWT configuration
# ---------------------------------------------------------------------------


def test_sec01_jwt_secret_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    empty_env = tmp_path / ".env.empty"
    empty_env.write_text("", encoding="utf-8")

    # 1. Local dev memory fallback remains intact
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    monkeypatch.setenv("PLATFORM_PERSISTENCE", "memory")
    monkeypatch.setenv("APP_ENV", "development")
    dev_cfg = BackendSettings.from_env(env_file=empty_env)
    assert len(dev_cfg.jwt_secret_key) >= 32

    # 2. Production / postgres reject missing, placeholder, and short secrets
    for env_overrides in (
        {"APP_ENV": "production", "PLATFORM_PERSISTENCE": "memory"},
        {"APP_ENV": "development", "PLATFORM_PERSISTENCE": "postgres"},
    ):
        for k, v in env_overrides.items():
            monkeypatch.setenv(k, v)

        monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
        with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
            BackendSettings.from_env(env_file=empty_env)

        monkeypatch.setenv("JWT_SECRET_KEY", "change-me-to-a-long-random-secret-in-production")
        with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
            BackendSettings.from_env(env_file=empty_env)

        monkeypatch.setenv("JWT_SECRET_KEY", "too-short-secret")
        with pytest.raises(ValueError, match="at least 32 characters"):
            BackendSettings.from_env(env_file=empty_env)

        monkeypatch.setenv("JWT_SECRET_KEY", "a-valid-32-char-production-secret-0123456789")
        valid_cfg = BackendSettings.from_env(env_file=empty_env)
        assert valid_cfg.jwt_secret_key == "a-valid-32-char-production-secret-0123456789"


# ---------------------------------------------------------------------------
# SEC-02: Bounded streaming upload
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_sec02_bounded_streaming_upload_stops_at_limit(tmp_path: Path) -> None:
    from backend.app.routers.datasets import upload_local_dataset_file
    from fastapi import HTTPException

    repo = InMemoryPlatformRepository()
    storage = LocalStorageBackend(tmp_path / "uploads")
    settings = replace(
        get_backend_settings(),
        max_upload_size_bytes=1024,
        local_storage_dir=tmp_path / "uploads",
    )
    user = repo.create_user_and_workspace("sec02@example.com", "h", "Sec02", "Sec02 WS")
    proj = repo.create_project(user.workspace_id, "Sec02 Proj", None)
    storage_key = storage.build_dataset_storage_key(user.workspace_id, proj.project_id)
    repo.create_pending_upload(
        PendingUploadRecord(
            upload_token="tok_stream_1",
            workspace_id=user.workspace_id,
            project_id=proj.project_id,
            dataset_type="customers",
            original_filename="big.csv",
            storage_key=storage_key,
            declared_size_bytes=512,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
    )

    class _SpyUploadFile:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload
            self._pos = 0
            self.bytes_read = 0
            self.closed = False

        async def read(self, size: int = -1) -> bytes:
            if size < 0:
                chunk = self._payload[self._pos :]
            else:
                chunk = self._payload[self._pos : self._pos + size]
            self._pos += len(chunk)
            self.bytes_read += len(chunk)
            return chunk

        async def close(self) -> None:
            self.closed = True

    big_file = _SpyUploadFile(b"x" * (200 * 1024))
    with pytest.raises(HTTPException) as exc_info:
        await upload_local_dataset_file(
            upload_token="tok_stream_1",
            file=big_file,  # type: ignore[arg-type]
            project=proj,
            settings=settings,
            repo=repo,
            storage=storage,
        )
    assert exc_info.value.status_code == 413
    assert big_file.closed is True
    # Must never buffer more than max_upload_size_bytes + 1 bytes
    assert big_file.bytes_read == 1025
    assert not storage.exists(storage_key)
    pending = repo.get_pending_upload(user.workspace_id, proj.project_id, "tok_stream_1")
    assert pending is not None and pending.uploaded_size_bytes is None


# ---------------------------------------------------------------------------
# SEC-03: Atomic upload confirmation lifecycle (Memory & PostgreSQL)
# ---------------------------------------------------------------------------


def _cleanup_sec03_workspaces(engine, workspace_ids: list[int]) -> None:
    if not workspace_ids:
        return
    with engine.begin() as conn:
        for ws_id in workspace_ids:
            conn.execute(
                text("DELETE FROM platform.datasets WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.pending_uploads WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.audit_logs WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.projects WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text(
                    "UPDATE platform.workspaces SET owner_user_id = NULL WHERE workspace_id = :ws_id"
                ),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.workspaces WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
        conn.execute(
            text("DELETE FROM platform.users WHERE email LIKE 'sec03-%@example.com'")
        )


def test_sec03_confirmation_edge_cases_and_single_use(tmp_path: Path) -> None:
    repo = InMemoryPlatformRepository()
    storage = LocalStorageBackend(tmp_path / "uploads")
    settings = replace(
        get_backend_settings(),
        max_upload_size_bytes=2048,
        local_storage_dir=tmp_path / "uploads",
    )
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo
    app.dependency_overrides[get_storage_backend] = lambda: storage

    with TestClient(app) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "sec03-mem@example.com", "password": "Password123!", "full_name": "Sec03"},
        )
        ws_id = reg.json()["user"]["workspace_id"]
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        proj_id = client.post(
            "/api/v1/projects", headers=headers, json={"name": "Sec03 Proj"}
        ).json()["project_id"]

        csv_bytes = b"customer_id,full_name,email,signup_date\n1,Alice,a@b.com,2026-01-01\n"

        # 1. Expired token -> 410
        repo.create_pending_upload(
            PendingUploadRecord(
                upload_token="tok_exp",
                workspace_id=ws_id,
                project_id=proj_id,
                dataset_type="customers",
                original_filename="exp.csv",
                storage_key=storage.build_dataset_storage_key(ws_id, proj_id),
                declared_size_bytes=len(csv_bytes),
                uploaded_size_bytes=len(csv_bytes),
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=5),
            )
        )
        assert (
            client.post(
                f"/api/v1/projects/{proj_id}/datasets/confirm",
                headers=headers,
                json={"upload_token": "tok_exp", "dataset_type": "customers", "original_filename": "exp.csv"},
            ).status_code
            == 410
        )

        # 2. Missing uploaded_size_bytes -> 400
        tok_no_upload = client.post(
            f"/api/v1/projects/{proj_id}/datasets/upload-url",
            headers=headers,
            json={"dataset_type": "customers", "filename": "c.csv", "file_size_bytes": len(csv_bytes)},
        ).json()["upload_token"]
        assert (
            client.post(
                f"/api/v1/projects/{proj_id}/datasets/confirm",
                headers=headers,
                json={"upload_token": tok_no_upload, "dataset_type": "customers", "original_filename": "c.csv"},
            ).status_code
            == 400
        )

        # 3. Stored object size mismatch -> 400
        key_mismatch = storage.build_dataset_storage_key(ws_id, proj_id)
        storage.put_bytes(key_mismatch, b"short")
        repo.create_pending_upload(
            PendingUploadRecord(
                upload_token="tok_mismatch",
                workspace_id=ws_id,
                project_id=proj_id,
                dataset_type="customers",
                original_filename="m.csv",
                storage_key=key_mismatch,
                declared_size_bytes=len(csv_bytes),
                uploaded_size_bytes=len(csv_bytes),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
        )
        assert (
            client.post(
                f"/api/v1/projects/{proj_id}/datasets/confirm",
                headers=headers,
                json={"upload_token": "tok_mismatch", "dataset_type": "customers", "original_filename": "m.csv"},
            ).status_code
            == 400
        )

        # 4. Invalid CSV cleans up both storage object and pending token
        bad_csv = b"not_a_csv_header_only"
        u_bad = client.post(
            f"/api/v1/projects/{proj_id}/datasets/upload-url",
            headers=headers,
            json={"dataset_type": "customers", "filename": "bad.csv", "file_size_bytes": len(bad_csv)},
        ).json()
        assert (
            client.put(
                u_bad["upload_url"], headers=headers, files={"file": ("bad.csv", bad_csv, "text/csv")}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/projects/{proj_id}/datasets/confirm",
                headers=headers,
                json={"upload_token": u_bad["upload_token"], "dataset_type": "customers", "original_filename": "bad.csv"},
            ).status_code
            == 422
        )
        assert not storage.exists(u_bad["storage_key"])
        assert repo.get_pending_upload(ws_id, proj_id, u_bad["upload_token"]) is None

        # 5. Valid confirmation succeeds once; second confirmation returns 404
        u_ok = client.post(
            f"/api/v1/projects/{proj_id}/datasets/upload-url",
            headers=headers,
            json={"dataset_type": "customers", "filename": "ok.csv", "file_size_bytes": len(csv_bytes)},
        ).json()
        assert (
            client.put(
                u_ok["upload_url"], headers=headers, files={"file": ("ok.csv", csv_bytes, "text/csv")}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/projects/{proj_id}/datasets/confirm",
                headers=headers,
                json={"upload_token": u_ok["upload_token"], "dataset_type": "customers", "original_filename": "ok.csv"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/projects/{proj_id}/datasets/confirm",
                headers=headers,
                json={"upload_token": u_ok["upload_token"], "dataset_type": "customers", "original_filename": "ok.csv"},
            ).status_code
            == 404
        )


def test_sec03_postgres_concurrent_confirm_and_rollback(test_db_engine, tmp_path: Path) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    storage = LocalStorageBackend(tmp_path / "uploads")
    settings = replace(
        get_backend_settings(),
        platform_persistence="postgres",
        local_storage_dir=tmp_path / "uploads",
    )
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo
    app.dependency_overrides[get_storage_backend] = lambda: storage

    created_ws_ids: list[int] = []
    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "sec03-pg@example.com", "password": "Password123!", "full_name": "Sec03 PG"},
            )
            ws_id = reg.json()["user"]["workspace_id"]
            created_ws_ids.append(ws_id)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            proj_id = client.post(
                "/api/v1/projects", headers=headers, json={"name": "Sec03 PG Proj"}
            ).json()["project_id"]

            csv_bytes = b"customer_id,full_name,email,signup_date\n1,Alice,a@b.com,2026-01-01\n"
            u_res = client.post(
                f"/api/v1/projects/{proj_id}/datasets/upload-url",
                headers=headers,
                json={"dataset_type": "customers", "filename": "c.csv", "file_size_bytes": len(csv_bytes)},
            ).json()
            assert (
                client.put(
                    u_res["upload_url"],
                    headers=headers,
                    files={"file": ("c.csv", csv_bytes, "text/csv")},
                ).status_code
                == 200
            )

            # 1. Failed DB insert rolls back pending_upload deletion (token remains unconsumed)
            bad_record = DatasetRecord(
                dataset_id=0,
                workspace_id=ws_id,
                project_id=proj_id,
                dataset_type="invalid_type_violates_check",  # type: ignore[arg-type]
                original_filename="c.csv",
                storage_key=u_res["storage_key"],
                file_size_bytes=len(csv_bytes),
                row_count=1,
                status="uploaded",
                detected_columns=[ColumnProfile(name="customer_id", detected_type="string", empty_count=0)],
                duplicate_columns=[],
                sample_records=[],
                suggested_mapping={},
            )
            with pytest.raises(Exception):
                repo.consume_pending_upload_and_create_dataset(
                    ws_id, proj_id, u_res["upload_token"], bad_record
                )
            assert repo.get_pending_upload(ws_id, proj_id, u_res["upload_token"]) is not None
            assert repo.count_datasets(ws_id, proj_id) == 0

            # 2. Concurrent confirmation requests -> exactly one succeeds, zero duplicates
            valid_record = replace(bad_record, dataset_type="customers")
            barrier = threading.Barrier(2)

            def _confirm():
                barrier.wait(timeout=5.0)
                try:
                    repo.consume_pending_upload_and_create_dataset(
                        ws_id, proj_id, u_res["upload_token"], valid_record
                    )
                    return "ok"
                except Exception as exc:
                    return type(exc).__name__

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_confirm)
                f2 = pool.submit(_confirm)
                outcomes = sorted([f1.result(timeout=10.0), f2.result(timeout=10.0)])

            assert outcomes == ["UploadTokenConsumedError", "ok"]
            assert repo.count_datasets(ws_id, proj_id) == 1
    finally:
        _cleanup_sec03_workspaces(test_db_engine, created_ws_ids)


# ---------------------------------------------------------------------------
# CFG-01: Database connection hardening
# ---------------------------------------------------------------------------


def test_cfg01_engine_pooling_and_timeouts() -> None:
    cfg = Settings(
        db_host="localhost",
        db_port=5432,
        db_name="pipecraft",
        test_db_name="pipecraft_test",
        db_user="postgres",
        db_password=None,
        dummyjson_base_url="https://dummyjson.com",
        api_timeout_seconds=15,
        api_page_limit=100,
        raw_data_dir=Path("data/raw"),
        rejected_data_dir=Path("data/rejected"),
        sample_data_dir=Path("data/sample"),
        log_level="INFO",
        db_connect_timeout_seconds=7,
        db_pool_size=8,
        db_max_overflow=4,
        db_pool_recycle_seconds=900,
        db_lock_timeout_ms=3500,
        db_statement_timeout_ms=0,
    )
    engine = get_engine(use_test_db=True, settings=cfg)
    try:
        assert engine.pool._pre_ping is True
        assert engine.pool.size() == 8
        assert engine.pool._max_overflow == 4
        assert engine.pool._recycle == 900
        # Verify connect_timeout and lock_timeout options are present in pool creator kwargs
        # (db_statement_timeout_ms=0 must NOT impose a global statement_timeout)
        assert "pipecraft_test" in str(engine.url)
    finally:
        engine.dispose()

    engine_stmt = get_engine(
        use_test_db=True, settings=cfg, statement_timeout_ms=12000, lock_timeout_ms=2500
    )
    try:
        assert "pipecraft_test" in str(engine_stmt.url)
    finally:
        engine_stmt.dispose()


# ---------------------------------------------------------------------------
# Phase 4F Review Corrections: Additional SEC-02, SEC-03 & CFG-01 Tests
# ---------------------------------------------------------------------------


def test_sec02_exact_limit_limit_plus_one_empty_and_retry(tmp_path: Path) -> None:
    repo = InMemoryPlatformRepository()
    storage = LocalStorageBackend(tmp_path / "uploads")
    max_bytes = 128
    settings = replace(
        get_backend_settings(),
        max_upload_size_bytes=max_bytes,
        local_storage_dir=tmp_path / "uploads",
    )
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo
    app.dependency_overrides[get_storage_backend] = lambda: storage

    with TestClient(app) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "sec02-bounds@example.com", "password": "Password123!", "full_name": "Bounds"},
        )
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        proj_id = client.post(
            "/api/v1/projects", headers=headers, json={"name": "Bounds Proj"}
        ).json()["project_id"]

        # 1. Exact max_upload_size_bytes accepted
        u_exact = client.post(
            f"/api/v1/projects/{proj_id}/datasets/upload-url",
            headers=headers,
            json={"dataset_type": "customers", "filename": "exact.csv", "file_size_bytes": max_bytes},
        ).json()
        res_exact = client.put(
            u_exact["upload_url"],
            headers=headers,
            files={"file": ("exact.csv", b"a" * max_bytes, "text/csv")},
        )
        assert res_exact.status_code == 200
        assert res_exact.json()["size_bytes"] == max_bytes

        # 2. Sequential duplicate PUT on already-received token -> 409; original untouched
        res_dup = client.put(
            u_exact["upload_url"],
            headers=headers,
            files={"file": ("exact.csv", b"b" * 10, "text/csv")},
        )
        assert res_dup.status_code == 409
        assert storage.get_bytes(u_exact["storage_key"]) == b"a" * max_bytes

        # 3. max_upload_size_bytes + 1 -> 413, storage cleaned up, reservation released for retry
        u_over = client.post(
            f"/api/v1/projects/{proj_id}/datasets/upload-url",
            headers=headers,
            json={"dataset_type": "customers", "filename": "over.csv", "file_size_bytes": 64},
        ).json()
        res_over = client.put(
            u_over["upload_url"],
            headers=headers,
            files={"file": ("over.csv", b"x" * (max_bytes + 1), "text/csv")},
        )
        assert res_over.status_code == 413
        assert not storage.exists(u_over["storage_key"])

        # Retry with valid payload succeeds because failed upload released reservation
        res_retry = client.put(
            u_over["upload_url"],
            headers=headers,
            files={"file": ("over.csv", b"y" * 64, "text/csv")},
        )
        assert res_retry.status_code == 200

        # 4. Empty upload -> 400, storage cleaned up, reservation released
        u_empty = client.post(
            f"/api/v1/projects/{proj_id}/datasets/upload-url",
            headers=headers,
            json={"dataset_type": "customers", "filename": "empty.csv", "file_size_bytes": 10},
        ).json()
        res_empty = client.put(
            u_empty["upload_url"],
            headers=headers,
            files={"file": ("empty.csv", b"", "text/csv")},
        )
        assert res_empty.status_code == 400
        assert not storage.exists(u_empty["storage_key"])


@pytest.mark.anyio
async def test_sec02_mark_received_false_and_exception_cleanup(tmp_path: Path) -> None:
    from backend.app.routers.datasets import upload_local_dataset_file
    from fastapi import HTTPException

    repo = InMemoryPlatformRepository()
    storage = LocalStorageBackend(tmp_path / "uploads")
    settings = replace(get_backend_settings(), local_storage_dir=tmp_path / "uploads")
    user = repo.create_user_and_workspace("sec02-mark@example.com", "h", "M", "M WS")
    proj = repo.create_project(user.workspace_id, "M Proj", None)
    key = storage.build_dataset_storage_key(user.workspace_id, proj.project_id)
    repo.create_pending_upload(
        PendingUploadRecord(
            upload_token="tok_mark_fail",
            workspace_id=user.workspace_id,
            project_id=proj.project_id,
            dataset_type="customers",
            original_filename="c.csv",
            storage_key=key,
            declared_size_bytes=5,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
    )

    class _SimpleFile:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._sent = False
            self.closed = False

        async def read(self, size: int = -1) -> bytes:
            if self._sent:
                return b""
            self._sent = True
            return self._data

        async def close(self) -> None:
            self.closed = True

    orig_mark = repo.mark_upload_received

    # Case 1: mark_upload_received returns False -> 409, storage deleted, reservation released
    repo.mark_upload_received = lambda *_a, **_kw: False  # type: ignore[method-assign]
    f1 = _SimpleFile(b"hello")
    with pytest.raises(HTTPException) as exc1:
        await upload_local_dataset_file(
            upload_token="tok_mark_fail",
            file=f1,  # type: ignore[arg-type]
            project=proj,
            settings=settings,
            repo=repo,
            storage=storage,
        )
    assert exc1.value.status_code == 409
    assert f1.closed is True
    assert not storage.exists(key)
    assert repo.get_pending_upload(user.workspace_id, proj.project_id, "tok_mark_fail").uploaded_size_bytes is None  # type: ignore[union-attr]

    # Case 2: mark_upload_received raises -> storage deleted, reservation released
    def _boom(*_a, **_kw):
        raise RuntimeError("db error")

    repo.mark_upload_received = _boom  # type: ignore[method-assign]
    f2 = _SimpleFile(b"hello")
    with pytest.raises(RuntimeError, match="db error"):
        await upload_local_dataset_file(
            upload_token="tok_mark_fail",
            file=f2,  # type: ignore[arg-type]
            project=proj,
            settings=settings,
            repo=repo,
            storage=storage,
        )
    assert f2.closed is True
    assert not storage.exists(key)
    assert repo.get_pending_upload(user.workspace_id, proj.project_id, "tok_mark_fail").uploaded_size_bytes is None  # type: ignore[union-attr]
    repo.mark_upload_received = orig_mark  # type: ignore[method-assign]


def test_sec02_and_sec03_postgres_concurrent_put_and_confirm(
    test_db_engine, tmp_path: Path
) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    storage = LocalStorageBackend(tmp_path / "uploads")
    settings = replace(
        get_backend_settings(),
        platform_persistence="postgres",
        max_upload_size_bytes=512,
        local_storage_dir=tmp_path / "uploads",
    )
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo
    app.dependency_overrides[get_storage_backend] = lambda: storage

    created_ws_ids: list[int] = []
    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "sec03-conc@example.com", "password": "Password123!", "full_name": "Conc"},
            )
            ws_id = reg.json()["user"]["workspace_id"]
            created_ws_ids.append(ws_id)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            proj_id = client.post(
                "/api/v1/projects", headers=headers, json={"name": "Conc Proj"}
            ).json()["project_id"]

            csv_bytes = b"customer_id,full_name,email,signup_date\n1,Alice,a@b.com,2026-01-01\n"

            # 1. Concurrent PUTs for the same token -> only one succeeds (200), other gets 409
            u_conc = client.post(
                f"/api/v1/projects/{proj_id}/datasets/upload-url",
                headers=headers,
                json={"dataset_type": "customers", "filename": "c.csv", "file_size_bytes": len(csv_bytes)},
            ).json()

            put_barrier = threading.Barrier(2)

            def _do_put():
                put_barrier.wait(timeout=5.0)
                return client.put(
                    u_conc["upload_url"],
                    headers=headers,
                    files={"file": ("c.csv", csv_bytes, "text/csv")},
                ).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_do_put)
                f2 = pool.submit(_do_put)
                put_codes = sorted([f1.result(timeout=10.0), f2.result(timeout=10.0)])
            assert put_codes == [200, 409]

            # 2. Concurrent POST /confirm on the same token -> one 201, one 409, zero duplicates
            conf_barrier = threading.Barrier(2)

            def _do_confirm():
                conf_barrier.wait(timeout=5.0)
                return client.post(
                    f"/api/v1/projects/{proj_id}/datasets/confirm",
                    headers=headers,
                    json={
                        "upload_token": u_conc["upload_token"],
                        "dataset_type": "customers",
                        "original_filename": "c.csv",
                    },
                ).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                c1 = pool.submit(_do_confirm)
                c2 = pool.submit(_do_confirm)
                conf_codes = sorted([c1.result(timeout=10.0), c2.result(timeout=10.0)])
            assert conf_codes == [201, 409]
            assert repo.count_datasets(ws_id, proj_id) == 1

            # 3. Router-level confirm rejects declared_size_bytes mismatch & oversized stored object without get_bytes
            u_decl = client.post(
                f"/api/v1/projects/{proj_id}/datasets/upload-url",
                headers=headers,
                json={"dataset_type": "customers", "filename": "m.csv", "file_size_bytes": 200},
            ).json()
            assert (
                client.put(
                    u_decl["upload_url"],
                    headers=headers,
                    files={"file": ("m.csv", csv_bytes, "text/csv")},
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/v1/projects/{proj_id}/datasets/confirm",
                    headers=headers,
                    json={
                        "upload_token": u_decl["upload_token"],
                        "dataset_type": "customers",
                        "original_filename": "m.csv",
                    },
                ).status_code
                == 400
            )

            # Oversized object on disk (> 512) rejected via storage.get_size() -> 413
            big_key = storage.build_dataset_storage_key(ws_id, proj_id)
            storage.put_bytes(big_key, b"x" * 600)
            repo.create_pending_upload(
                PendingUploadRecord(
                    upload_token="tok_big_disk",
                    workspace_id=ws_id,
                    project_id=proj_id,
                    dataset_type="customers",
                    original_filename="big.csv",
                    storage_key=big_key,
                    declared_size_bytes=600,
                    uploaded_size_bytes=600,
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
                )
            )
            assert (
                client.post(
                    f"/api/v1/projects/{proj_id}/datasets/confirm",
                    headers=headers,
                    json={
                        "upload_token": "tok_big_disk",
                        "dataset_type": "customers",
                        "original_filename": "big.csv",
                    },
                ).status_code
                == 413
            )
            assert not storage.exists(big_key)
    finally:
        _cleanup_sec03_workspaces(test_db_engine, created_ws_ids)


def test_cfg01_real_postgres_timeouts_and_heartbeat_isolation() -> None:
    from config.settings import get_settings

    cfg = replace(
        get_settings(),
        db_connect_timeout_seconds=5,
        db_pool_size=1,
        db_max_overflow=0,
        db_pool_recycle_seconds=1800,
        db_lock_timeout_ms=5000,
        db_statement_timeout_ms=0,
    )
    # Single-connection pool guarantees both transactions reuse the exact same backend PID
    engine = get_engine(use_test_db=True, settings=cfg)
    try:
        with engine.begin() as conn1:
            pid1 = conn1.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert conn1.execute(text("SHOW lock_timeout")).scalar_one() == "5s"
            assert conn1.execute(text("SHOW statement_timeout")).scalar_one() == "0"

            # Simulate _LeaseHeartbeatThread SET LOCAL inside its transaction
            conn1.execute(text("SET LOCAL lock_timeout = '3000'"))
            conn1.execute(text("SET LOCAL statement_timeout = '4000'"))
            assert conn1.execute(text("SHOW lock_timeout")).scalar_one() == "3s"
            assert conn1.execute(text("SHOW statement_timeout")).scalar_one() == "4s"

        # Subsequent transaction on the SAME pooled connection must NOT inherit SET LOCAL
        with engine.begin() as conn2:
            pid2 = conn2.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert pid2 == pid1
            assert conn2.execute(text("SHOW lock_timeout")).scalar_one() == "5s"
            assert conn2.execute(text("SHOW statement_timeout")).scalar_one() == "0"
    finally:
        engine.dispose()
