"""Unit and API integration tests for the PipeCraft 2.0 FastAPI backend."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.dependencies import get_platform_repo, get_storage_backend
from backend.app.main import create_app
from backend.app.repositories.platform_repo import InMemoryPlatformRepository
from backend.app.storage.local import LocalStorageBackend


@pytest.fixture()
def api_client(tmp_path: Path) -> TestClient:
    """Provide an isolated FastAPI TestClient backed by temp storage and fresh memory repo."""
    app = create_app()
    repo = InMemoryPlatformRepository()
    storage = LocalStorageBackend(tmp_path / "uploads")

    app.dependency_overrides[get_platform_repo] = lambda: repo
    app.dependency_overrides[get_storage_backend] = lambda: storage

    with TestClient(app) as client:
        yield client

    app.dependency_overrides.clear()


def _register_and_auth(client: TestClient, email: str, name: str = "Test User") -> dict[str, str]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "strongpassword123", "full_name": name},
    )
    assert res.status_code == 201
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_healthcheck(api_client: TestClient) -> None:
    res = api_client.get("/api/v1/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_auth_register_login_me_and_unauthorized_access(api_client: TestClient) -> None:
    # Unauthenticated /me fails with 401
    assert api_client.get("/api/v1/auth/me").status_code == 401

    headers = _register_and_auth(api_client, "alice@example.com", "Alice")
    me_res = api_client.get("/api/v1/auth/me", headers=headers)
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "alice@example.com"

    # Duplicate registration fails with 409
    dup_res = api_client.post(
        "/api/v1/auth/register",
        json={"email": "alice@example.com", "password": "strongpassword123", "full_name": "Alice"},
    )
    assert dup_res.status_code == 409

    # Login succeeds with valid password, fails with wrong password
    bad_login = api_client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "wrongpassword"},
    )
    assert bad_login.status_code == 401

    good_login = api_client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "strongpassword123"},
    )
    assert good_login.status_code == 200
    assert "access_token" in good_login.json()


def test_workspace_isolation_prevents_cross_user_project_and_dataset_access(
    api_client: TestClient,
) -> None:
    headers_alice = _register_and_auth(api_client, "alice@example.com", "Alice")
    headers_bob = _register_and_auth(api_client, "bob@example.com", "Bob")

    create_res = api_client.post(
        "/api/v1/projects",
        json={"name": "Alice Retail Project", "description": "Private"},
        headers=headers_alice,
    )
    assert create_res.status_code == 201
    project_id = create_res.json()["project_id"]

    # Bob cannot list, get, or delete Alice's project
    assert api_client.get("/api/v1/projects", headers=headers_bob).json() == []
    assert api_client.get(f"/api/v1/projects/{project_id}", headers=headers_bob).status_code == 404
    assert api_client.delete(f"/api/v1/projects/{project_id}", headers=headers_bob).status_code == 404


def test_csv_upload_preview_and_column_mapping_flow(api_client: TestClient) -> None:
    headers = _register_and_auth(api_client, "de@example.com", "Data Engineer")
    proj_res = api_client.post(
        "/api/v1/projects",
        json={"name": "Customer ETL", "description": "Phase 2A test"},
        headers=headers,
    )
    project_id = proj_res.json()["project_id"]

    csv_bytes = (
        b"customer_id,full_name,email,signup_date,city\n"
        b"CUST-1,Aarav Sharma,aarav@example.com,2024-05-01,Bengaluru\n"
        b"CUST-2,Priya Patel,priya@example.com,2024-06-15,\n"
    )

    # 1. Request upload URL
    url_res = api_client.post(
        f"/api/v1/projects/{project_id}/datasets/upload-url",
        json={
            "dataset_type": "customers",
            "filename": "../../etc/evil_customers.csv",
            "file_size_bytes": len(csv_bytes),
        },
        headers=headers,
    )
    assert url_res.status_code == 200
    upload_meta = url_res.json()
    # Storage key must use UUID, never raw user path
    assert ".." not in upload_meta["storage_key"]
    assert "evil_customers" not in upload_meta["storage_key"]

    # 2. Upload file bytes
    put_res = api_client.put(
        upload_meta["upload_url"],
        files={"file": ("customers.csv", csv_bytes, "text/csv")},
        headers=headers,
    )
    assert put_res.status_code == 200

    # 3. Confirm & inspect
    confirm_res = api_client.post(
        f"/api/v1/projects/{project_id}/datasets/confirm",
        json={
            "upload_token": upload_meta["upload_token"],
            "dataset_type": "customers",
            "original_filename": "customers.csv",
        },
        headers=headers,
    )
    assert confirm_res.status_code == 201
    dataset = confirm_res.json()
    assert dataset["row_count"] == 2
    assert dataset["status"] == "uploaded"

    # 4. Preview & suggested mapping (project-scoped)
    preview_res = api_client.get(
        f"/api/v1/projects/{project_id}/datasets/{dataset['dataset_id']}/preview",
        headers=headers,
    )
    assert preview_res.status_code == 200
    preview = preview_res.json()
    assert preview["suggested_mapping"]["customer_id"] == "customer_id"
    assert preview["suggested_mapping"]["email"] == "email"

    # 5. Incomplete mapping keeps status uploaded and lists missing required fields
    incomplete_res = api_client.post(
        f"/api/v1/projects/{project_id}/datasets/{dataset['dataset_id']}/mapping",
        json={"mapping": {"customer_id": "customer_id"}},
        headers=headers,
    )
    assert incomplete_res.status_code == 200
    assert incomplete_res.json()["status"] == "uploaded"
    assert "email" in incomplete_res.json()["missing_required_fields"]

    # 6. Complete mapping sets status mapped
    complete_res = api_client.post(
        f"/api/v1/projects/{project_id}/datasets/{dataset['dataset_id']}/mapping",
        json={"mapping": preview["suggested_mapping"]},
        headers=headers,
    )
    assert complete_res.status_code == 200
    assert complete_res.json()["status"] == "mapped"
    assert complete_res.json()["missing_required_fields"] == []

    # 7. Same-workspace Project B cannot access or mutate Project A's dataset or upload token
    proj_b = api_client.post(
        "/api/v1/projects",
        json={"name": "Project B"},
        headers=headers,
    ).json()["project_id"]
    assert (
        api_client.get(
            f"/api/v1/projects/{proj_b}/datasets/{dataset['dataset_id']}/preview",
            headers=headers,
        ).status_code
        == 404
    )
    assert (
        api_client.post(
            f"/api/v1/projects/{proj_b}/datasets/{dataset['dataset_id']}/mapping",
            json={"mapping": preview["suggested_mapping"]},
            headers=headers,
        ).status_code
        == 404
    )
    assert (
        api_client.put(
            f"/api/v1/projects/{proj_b}/datasets/upload/{upload_meta['upload_token']}",
            files={"file": ("customers.csv", csv_bytes, "text/csv")},
            headers=headers,
        ).status_code
        == 404
    )


def test_upload_rejects_non_csv_oversized_and_empty_files(api_client: TestClient) -> None:
    headers = _register_and_auth(api_client, "guard@example.com", "Guard")
    project_id = api_client.post(
        "/api/v1/projects", json={"name": "Validation Project"}, headers=headers
    ).json()["project_id"]

    # Non-CSV rejected
    bad_ext = api_client.post(
        f"/api/v1/projects/{project_id}/datasets/upload-url",
        json={"dataset_type": "products", "filename": "data.json", "file_size_bytes": 100},
        headers=headers,
    )
    assert bad_ext.status_code == 400

    # Oversized rejected
    too_big = api_client.post(
        f"/api/v1/projects/{project_id}/datasets/upload-url",
        json={
            "dataset_type": "products",
            "filename": "huge.csv",
            "file_size_bytes": 50 * 1024 * 1024,
        },
        headers=headers,
    )
    assert too_big.status_code == 413

    # Empty CSV rejected
    url_meta = api_client.post(
        f"/api/v1/projects/{project_id}/datasets/upload-url",
        json={"dataset_type": "products", "filename": "empty.csv", "file_size_bytes": 10},
        headers=headers,
    ).json()
    empty_put = api_client.put(
        url_meta["upload_url"],
        files={"file": ("empty.csv", b"", "text/csv")},
        headers=headers,
    )
    assert empty_put.status_code == 400
