"""Focused tests for Phase 1 dataset_scope support on ETL job API and repository."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from backend.app.repositories.platform_repo import DatasetRecord, InMemoryPlatformRepository
from backend.app.routers.jobs import _to_job_response, _validate_project_datasets_ready
from backend.app.schemas.jobs import CreateJobRequest


def _ds(dataset_type: str, status: str = "mapped") -> DatasetRecord:
    return DatasetRecord(
        dataset_id=1,
        workspace_id=1,
        project_id=1,
        dataset_type=dataset_type,
        original_filename=f"{dataset_type}.csv",
        storage_key=f"workspaces/1/projects/1/datasets/{dataset_type}.csv",
        file_size_bytes=100,
        row_count=1,
        detected_columns=[],
        duplicate_columns=[],
        sample_records=[],
        suggested_mapping={},
        column_mapping={},
        status=status,
        created_at=datetime.now(timezone.utc),
    )


def test_create_job_request_defaults_and_validation() -> None:
    default_req = CreateJobRequest()
    assert default_req.dataset_scope == "all"

    for scope in ("all", "products", "customers", "orders"):
        req = CreateJobRequest(execution_mode="full", dataset_scope=scope)
        assert req.dataset_scope == scope

    with pytest.raises(ValidationError):
        CreateJobRequest(dataset_scope="invalid_scope")  # type: ignore[arg-type]


def test_dataset_scope_readiness_validation() -> None:
    # 'all' requires customers and orders
    with pytest.raises(HTTPException) as exc:
        _validate_project_datasets_ready([_ds("products")], "all")
    assert exc.value.status_code == 400

    _validate_project_datasets_ready([_ds("customers"), _ds("orders")], "all")

    # 'products' requires only mapped products
    _validate_project_datasets_ready([_ds("products")], "products")
    with pytest.raises(HTTPException):
        _validate_project_datasets_ready([_ds("products", status="uploaded")], "products")

    # 'customers' requires only mapped customers
    _validate_project_datasets_ready([_ds("customers")], "customers")

    # 'orders' requires only mapped orders
    _validate_project_datasets_ready([_ds("orders")], "orders")


def test_in_memory_repo_persists_dataset_scope() -> None:
    repo = InMemoryPlatformRepository()
    user = repo.create_user_and_workspace("scope@example.com", "hash", "Tester", "WS")
    proj = repo.create_project(user.workspace_id, "proj", None)

    job = repo.create_job(user.workspace_id, proj.project_id, "full", dataset_scope="products")
    assert job.dataset_scope == "products"

    fetched = repo.get_job(user.workspace_id, proj.project_id, job.job_id)
    assert fetched is not None and fetched.dataset_scope == "products"
    assert _to_job_response(fetched).dataset_scope == "products"
