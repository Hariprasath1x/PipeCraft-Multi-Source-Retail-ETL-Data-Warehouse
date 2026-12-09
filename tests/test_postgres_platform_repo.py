"""PostgreSQL integration tests for SqlAlchemyPlatformRepository on pipecraft_test."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from backend.app.config import BackendSettings, get_backend_settings
from backend.app.dependencies import get_platform_repo, get_storage_backend
from backend.app.main import create_app
from backend.app.repositories.platform_repo import (
    DatasetRecord,
    InMemoryPlatformRepository,
    PendingUploadRecord,
)
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository
from backend.app.schemas.datasets import ColumnProfile
from backend.app.services.auth_service import hash_password
from backend.app.storage.local import LocalStorageBackend


def test_postgres_repo_crud_persistence_and_audit_logs(test_db_engine) -> None:
    repo1 = SqlAlchemyPlatformRepository(test_db_engine)
    repo1.verify_schema_ready()

    user = repo1.create_user_and_workspace(
        email="Alice@Example.com",
        password_hash=hash_password("strongpass123"),
        full_name="Alice Engineer",
        workspace_name="Alice Workspace",
    )
    assert user.workspace_id >= 2  # 1 is reserved for CLI default

    # Duplicate email must fail cleanly
    with pytest.raises(ValueError, match="already exists"):
        repo1.create_user_and_workspace(
            email="alice@example.com",
            password_hash=hash_password("otherpass123"),
            full_name="Duplicate Alice",
            workspace_name=None,
        )

    project = repo1.create_project(user.workspace_id, "Q1 Retail", "Postgres persistence test")
    assert project.project_id >= 2

    pending = repo1.create_pending_upload(
        PendingUploadRecord(
            upload_token="tok_pg_001",
            workspace_id=user.workspace_id,
            project_id=project.project_id,
            dataset_type="customers",
            original_filename="customers.csv",
            storage_key=f"workspaces/{user.workspace_id}/projects/{project.project_id}/datasets/abc.csv",
            declared_size_bytes=128,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
    )
    received_ok = repo1.mark_upload_received(
        user.workspace_id, project.project_id, pending.upload_token, 128
    )
    assert received_ok is True

    ds = repo1.create_dataset(
        DatasetRecord(
            dataset_id=0,
            workspace_id=user.workspace_id,
            project_id=project.project_id,
            dataset_type="customers",
            original_filename="customers.csv",
            storage_key=pending.storage_key,
            file_size_bytes=128,
            row_count=2,
            status="uploaded",
            detected_columns=[ColumnProfile(name="customer_id", detected_type="string", empty_count=0)],
            duplicate_columns=[],
            sample_records=[{"customer_id": "CUST-1"}],
            suggested_mapping={"customer_id": "customer_id"},
        )
    )
    repo1.update_dataset_mapping(
        user.workspace_id,
        project.project_id,
        ds.dataset_id,
        {"customer_id": "customer_id"},
        "mapped",
    )
    repo1.record_audit_log(
        user.workspace_id, user.user_id, "dataset.mapped", "dataset", str(ds.dataset_id)
    )

    # New repository instance verifies persistence across sessions
    repo2 = SqlAlchemyPlatformRepository(test_db_engine)
    fetched_user = repo2.get_user_by_email("ALICE@example.com")
    assert fetched_user is not None and fetched_user.user_id == user.user_id
    assert repo2.get_user_by_id(user.user_id) is not None

    fetched_proj = repo2.get_project(user.workspace_id, project.project_id)
    assert fetched_proj is not None and fetched_proj.name == "Q1 Retail"
    assert repo2.count_datasets(user.workspace_id, project.project_id) == 1

    fetched_ds = repo2.get_dataset(user.workspace_id, project.project_id, ds.dataset_id)
    assert fetched_ds is not None and fetched_ds.status == "mapped"
    assert fetched_ds.column_mapping == {"customer_id": "customer_id"}

    with test_db_engine.connect() as conn:
        audit_cnt = conn.execute(
            text("SELECT COUNT(*) FROM platform.audit_logs WHERE workspace_id = :ws;"),
            {"ws": user.workspace_id},
        ).scalar_one()
        assert audit_cnt == 1


def test_postgres_repo_enforces_workspace_isolation(test_db_engine) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    alice = repo.create_user_and_workspace("alice@iso.test", hash_password("pass12345"), "Alice", None)
    bob = repo.create_user_and_workspace("bob@iso.test", hash_password("pass12345"), "Bob", None)

    alice_proj = repo.create_project(alice.workspace_id, "Alice Private", None)
    alice_ds = repo.create_dataset(
        DatasetRecord(
            dataset_id=0,
            workspace_id=alice.workspace_id,
            project_id=alice_proj.project_id,
            dataset_type="orders",
            original_filename="orders.csv",
            storage_key="workspaces/x/orders.csv",
            file_size_bytes=50,
            row_count=1,
            status="uploaded",
            detected_columns=[ColumnProfile(name="order_id", detected_type="string", empty_count=0)],
            duplicate_columns=[],
            sample_records=[{"order_id": "ORD-1"}],
            suggested_mapping={},
        )
    )

    # Bob cannot read, modify, or delete Alice's project or dataset
    assert repo.get_project(bob.workspace_id, alice_proj.project_id) is None
    assert repo.list_projects(bob.workspace_id) == []
    assert repo.soft_delete_project(bob.workspace_id, alice_proj.project_id) is False
    assert repo.get_dataset(bob.workspace_id, alice_proj.project_id, alice_ds.dataset_id) is None
    assert repo.list_datasets(bob.workspace_id, alice_proj.project_id) == []
    assert (
        repo.update_dataset_mapping(
            bob.workspace_id,
            alice_proj.project_id,
            alice_ds.dataset_id,
            {"order_id": "order_id"},
            "mapped",
        )
        is None
    )


def test_postgres_repo_enforces_same_workspace_cross_project_isolation(test_db_engine) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    user = repo.create_user_and_workspace("multi@proj.test", hash_password("pass12345"), "Multi", None)
    proj_a = repo.create_project(user.workspace_id, "Project A", None)
    proj_b = repo.create_project(user.workspace_id, "Project B", None)

    pending_a = repo.create_pending_upload(
        PendingUploadRecord(
            upload_token="tok_proj_a",
            workspace_id=user.workspace_id,
            project_id=proj_a.project_id,
            dataset_type="customers",
            original_filename="a.csv",
            storage_key=f"workspaces/{user.workspace_id}/projects/{proj_a.project_id}/datasets/a.csv",
            declared_size_bytes=64,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        )
    )

    # Pending upload in Project A cannot be read or modified using Project B's scope
    assert repo.get_pending_upload(user.workspace_id, proj_b.project_id, pending_a.upload_token) is None
    assert (
        repo.mark_upload_received(user.workspace_id, proj_b.project_id, pending_a.upload_token, 64)
        is False
    )
    assert repo.get_pending_upload(user.workspace_id, proj_a.project_id, pending_a.upload_token) is not None

    ds_a = repo.create_dataset(
        DatasetRecord(
            dataset_id=0,
            workspace_id=user.workspace_id,
            project_id=proj_a.project_id,
            dataset_type="customers",
            original_filename="a.csv",
            storage_key=pending_a.storage_key,
            file_size_bytes=64,
            row_count=1,
            status="uploaded",
            detected_columns=[ColumnProfile(name="customer_id", detected_type="string", empty_count=0)],
            duplicate_columns=[],
            sample_records=[{"customer_id": "C-1"}],
            suggested_mapping={},
        )
    )

    # Dataset in Project A cannot be read or mapped using Project B's scope
    assert repo.get_dataset(user.workspace_id, proj_b.project_id, ds_a.dataset_id) is None
    assert (
        repo.update_dataset_mapping(
            user.workspace_id, proj_b.project_id, ds_a.dataset_id, {"customer_id": "customer_id"}, "mapped"
        )
        is None
    )
    # Project A's dataset remains untouched
    ds_a_after = repo.get_dataset(user.workspace_id, proj_a.project_id, ds_a.dataset_id)
    assert ds_a_after is not None and ds_a_after.status == "uploaded" and ds_a_after.column_mapping == {}


def test_fastapi_end_to_end_with_postgres_repository(test_db_engine, tmp_path: Path) -> None:
    app = create_app()
    pg_repo = SqlAlchemyPlatformRepository(test_db_engine)
    storage = LocalStorageBackend(tmp_path / "uploads")
    app.dependency_overrides[get_platform_repo] = lambda: pg_repo
    app.dependency_overrides[get_storage_backend] = lambda: storage

    with TestClient(app) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "pguser@example.com", "password": "strongpassword123", "full_name": "PG User"},
        )
        assert reg.status_code == 201
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        proj = client.post("/api/v1/projects", json={"name": "PG API Project"}, headers=headers)
        assert proj.status_code == 201
        pid = proj.json()["project_id"]

        csv_bytes = b"customer_id,full_name,email,signup_date\nCUST-1,Aarav,a@example.com,2024-05-01\n"
        u_res = client.post(
            f"/api/v1/projects/{pid}/datasets/upload-url",
            json={"dataset_type": "customers", "filename": "cust.csv", "file_size_bytes": len(csv_bytes)},
            headers=headers,
        ).json()

        assert (
            client.put(
                u_res["upload_url"],
                files={"file": ("cust.csv", csv_bytes, "text/csv")},
                headers=headers,
            ).status_code
            == 200
        )

        conf = client.post(
            f"/api/v1/projects/{pid}/datasets/confirm",
            json={"upload_token": u_res["upload_token"], "dataset_type": "customers", "original_filename": "cust.csv"},
            headers=headers,
        )
        assert conf.status_code == 201
        did = conf.json()["dataset_id"]

        prev = client.get(f"/api/v1/projects/{pid}/datasets/{did}/preview", headers=headers)
        assert prev.status_code == 200
        assert prev.json()["total_row_count"] == 1

    app.dependency_overrides.clear()


def test_repository_selection_and_unreachable_db_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    base = get_backend_settings()

    mem_repo = get_platform_repo(replace(base, platform_persistence="memory"))
    assert isinstance(mem_repo, InMemoryPlatformRepository)

    pg_repo = get_platform_repo(replace(base, platform_persistence="postgres"))
    assert isinstance(pg_repo, SqlAlchemyPlatformRepository)

    monkeypatch.setenv("PLATFORM_PERSISTENCE", "invalid_backend")
    with pytest.raises(ValueError, match="Invalid PLATFORM_PERSISTENCE"):
        BackendSettings.from_env()

    bad_engine = create_engine("postgresql+psycopg://postgres@localhost:59999/nonexistent")
    try:
        bad_repo = SqlAlchemyPlatformRepository(bad_engine)
        with pytest.raises(Exception):
            bad_repo.verify_schema_ready()
    finally:
        bad_engine.dispose()
