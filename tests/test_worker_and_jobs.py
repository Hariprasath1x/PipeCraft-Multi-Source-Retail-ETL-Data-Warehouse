"""Integration tests for asynchronous ETL jobs and PostgreSQL background worker on pipecraft_test."""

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
from backend.app.dependencies import get_platform_repo, get_storage_backend
from backend.app.main import create_app
from backend.app.repositories.platform_repo import DatasetRecord
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository
from backend.app.schemas.datasets import ColumnProfile
from backend.app.services.auth_service import hash_password
from backend.app.storage.local import LocalStorageBackend
from backend.worker.runner import (
    ETLWorker,
    WorkerConfig,
    _requeue_job,
    claim_next_job,
    process_job,
    recover_stale_jobs,
)
from config.settings import get_settings
from src.load.lease_manager import acquire_project_lease, release_project_lease
from src.load.metadata_loader import (
    JobOwnershipError,
    complete_job_in_tx,
    complete_pipeline_run,
    link_job_to_run,
    start_pipeline_run,
    update_job_stage,
)
from src.services.etl_service import UncertainCommitError


def _cleanup_workspace_data(engine, workspace_ids: list[int]) -> None:
    """Remove test workspace rows in FK-safe order from pipecraft_test."""
    if not workspace_ids:
        return
    with engine.begin() as conn:
        for ws_id in workspace_ids:
            conn.execute(
                text("DELETE FROM warehouse.fact_sales WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM warehouse.dim_products WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM warehouse.dim_customers WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM staging.stg_orders WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM staging.stg_customers WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM staging.stg_products WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM metadata.etl_watermarks WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.etl_rejected_records WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.etl_run_source_quality WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.etl_jobs WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM metadata.etl_pipeline_runs WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.project_execution_locks WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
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
            text(
                "DELETE FROM platform.users "
                "WHERE email LIKE 'worker-test-%@example.com' "
                "   OR email LIKE 'worker-other-%@example.com'"
            )
        )


def _upload_and_map_csv(
    client: TestClient,
    headers: dict[str, str],
    project_id: int,
    dataset_type: str,
    filename: str,
    csv_bytes: bytes,
    mapping: dict[str, str],
) -> int:
    url_res = client.post(
        f"/api/v1/projects/{project_id}/datasets/upload-url",
        headers=headers,
        json={
            "dataset_type": dataset_type,
            "filename": filename,
            "file_size_bytes": len(csv_bytes),
        },
    )
    assert url_res.status_code == 200
    token = url_res.json()["upload_token"]

    put_res = client.put(
        url_res.json()["upload_url"],
        headers=headers,
        files={"file": (filename, csv_bytes, "text/csv")},
    )
    assert put_res.status_code == 200

    confirm_res = client.post(
        f"/api/v1/projects/{project_id}/datasets/confirm",
        headers=headers,
        json={
            "upload_token": token,
            "dataset_type": dataset_type,
            "original_filename": filename,
        },
    )
    assert confirm_res.status_code == 201
    dataset_id = confirm_res.json()["dataset_id"]

    map_res = client.post(
        f"/api/v1/projects/{project_id}/datasets/{dataset_id}/mapping",
        headers=headers,
        json={"mapping": mapping},
    )
    assert map_res.status_code == 200
    assert map_res.json()["status"] == "mapped"
    return dataset_id


def test_job_api_authorization_and_worker_execution(test_db_engine, tmp_path: Path) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    storage_dir = tmp_path / "uploads"
    storage = LocalStorageBackend(storage_dir)
    settings = replace(
        get_backend_settings(),
        platform_persistence="postgres",
        local_storage_dir=storage_dir,
    )

    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo
    app.dependency_overrides[get_storage_backend] = lambda: storage

    created_ws_ids: list[int] = []
    try:
        with TestClient(app) as client:
            reg_a = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "worker-test-a@example.com",
                    "password": "Password123!",
                    "full_name": "Worker User A",
                    "workspace_name": "Worker WS A",
                },
            )
            assert reg_a.status_code == 201
            created_ws_ids.append(reg_a.json()["user"]["workspace_id"])
            headers_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}

            reg_b = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "worker-other-b@example.com",
                    "password": "Password123!",
                    "full_name": "Worker User B",
                    "workspace_name": "Worker WS B",
                },
            )
            assert reg_b.status_code == 201
            created_ws_ids.append(reg_b.json()["user"]["workspace_id"])
            headers_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

            proj_res = client.post(
                "/api/v1/projects",
                headers=headers_a,
                json={"name": "Worker E2E Project", "description": "Phase 3B test"},
            )
            assert proj_res.status_code == 201
            project_id = proj_res.json()["project_id"]

            # Cannot submit job before datasets are uploaded & mapped
            pre_submit = client.post(
                f"/api/v1/projects/{project_id}/jobs",
                headers=headers_a,
                json={"execution_mode": "incremental"},
            )
            assert pre_submit.status_code == 400

            products_csv = (
                "product_id,title,category,brand,sku,unit_price,discount_percentage,rating,stock,availability_status,source_updated_at\n"
                "101,Coffee Beans,Groceries,RoastCo,SKU-101,15.50,10,4.8,25,In Stock,2026-01-01T00:00:00Z\n"
            ).encode()
            customers_csv = (
                "customer_id,full_name,email,city,country,segment,signup_date,updated_at\n"
                "1,Alice Smith,alice@example.com,Seattle,USA,Consumer,2025-12-01,2026-01-01T00:00:00Z\n"
            ).encode()
            orders_csv = (
                "order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price,discount_amount,order_status,updated_at\n"
                "5001,1,1,101,2026-01-05,2,15.50,1.00,completed,2026-01-05T12:00:00Z\n"
            ).encode()

            _upload_and_map_csv(
                client,
                headers_a,
                project_id,
                "products",
                "products.csv",
                products_csv,
                {
                    "product_id": "product_id",
                    "title": "title",
                    "unit_price": "unit_price",
                    "category": "category",
                    "brand": "brand",
                    "sku": "sku",
                    "discount_percentage": "discount_percentage",
                    "rating": "rating",
                    "stock": "stock",
                    "availability_status": "availability_status",
                    "source_updated_at": "source_updated_at",
                },
            )
            _upload_and_map_csv(
                client,
                headers_a,
                project_id,
                "customers",
                "customers.csv",
                customers_csv,
                {
                    "customer_id": "customer_id",
                    "full_name": "full_name",
                    "email": "email",
                    "signup_date": "signup_date",
                    "city": "city",
                    "country": "country",
                    "segment": "segment",
                    "updated_at": "updated_at",
                },
            )
            _upload_and_map_csv(
                client,
                headers_a,
                project_id,
                "orders",
                "orders.csv",
                orders_csv,
                {
                    "order_id": "order_id",
                    "order_item_id": "order_item_id",
                    "customer_id": "customer_id",
                    "product_id": "product_id",
                    "order_date": "order_date",
                    "quantity": "quantity",
                    "unit_price": "unit_price",
                    "discount_amount": "discount_amount",
                    "order_status": "order_status",
                    "updated_at": "updated_at",
                },
            )

            submit_res = client.post(
                f"/api/v1/projects/{project_id}/jobs",
                headers=headers_a,
                json={"execution_mode": "full"},
            )
            assert submit_res.status_code == 201
            job_id = submit_res.json()["job_id"]
            assert submit_res.json()["status"] == "queued"
            assert submit_res.json()["run_id"] is None

            # Duplicate active job submission blocked (409 Conflict)
            dup_res = client.post(
                f"/api/v1/projects/{project_id}/jobs",
                headers=headers_a,
                json={"execution_mode": "full"},
            )
            assert dup_res.status_code == 409

            # Cross-workspace user cannot access project A's jobs
            assert client.get(f"/api/v1/projects/{project_id}/jobs", headers=headers_b).status_code == 404
            assert (
                client.get(f"/api/v1/projects/{project_id}/jobs/{job_id}", headers=headers_b).status_code
                == 404
            )

            # Execute worker cycle against pipecraft_test
            etl_cfg = replace(
                get_settings(),
                raw_data_dir=tmp_path / "raw",
                rejected_data_dir=tmp_path / "rejected",
            )
            worker = ETLWorker(
                engine=test_db_engine,
                config=WorkerConfig(use_test_db=True, local_storage_dir=storage_dir),
                etl_settings=etl_cfg,
            )
            assert worker.run_once() is True

            job_res = client.get(f"/api/v1/projects/{project_id}/jobs/{job_id}", headers=headers_a)
            assert job_res.status_code == 200
            job_body = job_res.json()
            assert job_body["status"] == "completed"
            assert job_body["run_id"] is not None
            assert job_body["records_processed"] == 3
            assert job_body["records_accepted"] == 3
            assert job_body["records_rejected"] == 0

            # Project last_run_status & dashboard summary reflect persisted job data
            proj_get = client.get(f"/api/v1/projects/{project_id}", headers=headers_a)
            assert proj_get.status_code == 200
            assert proj_get.json()["last_run_status"] == "completed"

            dash = client.get("/api/v1/dashboard/summary", headers=headers_a)
            assert dash.status_code == 200
            dash_body = dash.json()
            assert dash_body["total_runs"] == 1
            assert dash_body["successful_runs"] == 1
            assert dash_body["failed_runs"] == 0
            assert dash_body["latest_status"] == "completed"
            assert len(dash_body["recent_runs"]) == 1
    finally:
        _cleanup_workspace_data(test_db_engine, created_ws_ids)


def test_concurrent_workers_claim_disjoint_jobs_with_skip_locked(test_db_engine) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    created_ws_ids: list[int] = []
    try:
        user = repo.create_user_and_workspace(
            email="worker-test-concurrent@example.com",
            password_hash=hash_password("Password123!"),
            full_name="Concurrent Tester",
            workspace_name="Concurrent WS",
        )
        created_ws_ids.append(user.workspace_id)
        p1 = repo.create_project(user.workspace_id, "Proj 1", None)
        p2 = repo.create_project(user.workspace_id, "Proj 2", None)
        j1 = repo.create_job(user.workspace_id, p1.project_id, "incremental")
        j2 = repo.create_job(user.workspace_id, p2.project_id, "incremental")

        barrier = threading.Barrier(2)

        def _claim():
            barrier.wait(timeout=5.0)
            return claim_next_job(test_db_engine, claim_lease_seconds=30)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_claim)
            f2 = pool.submit(_claim)
            c1 = f1.result(timeout=10.0)
            c2 = f2.result(timeout=10.0)

        assert c1 is not None and c2 is not None
        assert {c1.job_id, c2.job_id} == {j1.job_id, j2.job_id}
        # Queue is now empty
        assert claim_next_job(test_db_engine, claim_lease_seconds=30) is None
    finally:
        _cleanup_workspace_data(test_db_engine, created_ws_ids)


def test_worker_recovery_stale_jobs_and_retry_limits(test_db_engine) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    created_ws_ids: list[int] = []
    try:
        user = repo.create_user_and_workspace(
            email="worker-test-recovery@example.com",
            password_hash=hash_password("Password123!"),
            full_name="Recovery Tester",
            workspace_name="Recovery WS",
        )
        created_ws_ids.append(user.workspace_id)
        p1 = repo.create_project(user.workspace_id, "Retry Proj", None)
        p2 = repo.create_project(user.workspace_id, "Exhausted Proj", None)
        p3 = repo.create_project(user.workspace_id, "Success Reconcile Proj", None)

        j1 = repo.create_job(user.workspace_id, p1.project_id, "incremental", max_attempts=3)
        j2 = repo.create_job(user.workspace_id, p2.project_id, "incremental", max_attempts=2)
        j3 = repo.create_job(user.workspace_id, p3.project_id, "incremental", max_attempts=3)

        stale_ts = datetime.now(timezone.utc) - timedelta(minutes=15)
        with test_db_engine.begin() as conn:
            r1 = start_pipeline_run(
                conn, "pipecraft_retail_etl", "incremental", "rec-1", user.workspace_id, p1.project_id
            )
            r2 = start_pipeline_run(
                conn, "pipecraft_retail_etl", "incremental", "rec-2", user.workspace_id, p2.project_id
            )
            r3 = start_pipeline_run(
                conn, "pipecraft_retail_etl", "incremental", "rec-3", user.workspace_id, p3.project_id
            )
            complete_pipeline_run(
                conn,
                r3,
                "success",
                10,
                10,
                0,
                workspace_id=user.workspace_id,
                project_id=p3.project_id,
            )
            conn.execute(
                text(
                    "UPDATE platform.etl_jobs "
                    "SET run_id = :r, status = 'extracting', current_stage = 'extracting', "
                    "    attempt_count = 1, worker_heartbeat_at = :ts "
                    "WHERE job_id = :j"
                ),
                {"r": r1, "ts": stale_ts, "j": j1.job_id},
            )
            conn.execute(
                text(
                    "UPDATE platform.etl_jobs "
                    "SET run_id = :r, status = 'loading', current_stage = 'loading', "
                    "    attempt_count = 2, worker_heartbeat_at = :ts "
                    "WHERE job_id = :j"
                ),
                {"r": r2, "ts": stale_ts, "j": j2.job_id},
            )
            conn.execute(
                text(
                    "UPDATE platform.etl_jobs "
                    "SET run_id = :r, status = 'loading', current_stage = 'loading', "
                    "    attempt_count = 1, worker_heartbeat_at = :ts "
                    "WHERE job_id = :j"
                ),
                {"r": r3, "ts": stale_ts, "j": j3.job_id},
            )

        recovered = recover_stale_jobs(test_db_engine, stale_job_seconds=300)
        assert recovered == 3

        j1_after = repo.get_job(user.workspace_id, p1.project_id, j1.job_id)
        j2_after = repo.get_job(user.workspace_id, p2.project_id, j2.job_id)
        j3_after = repo.get_job(user.workspace_id, p3.project_id, j3.job_id)

        assert j1_after is not None and j1_after.status == "queued" and j1_after.run_id is None
        assert j2_after is not None and j2_after.status == "failed"
        assert j3_after is not None and j3_after.status == "completed"
    finally:
        _cleanup_workspace_data(test_db_engine, created_ws_ids)


def test_worker_uncertain_commit_not_retried_and_invalid_datasets_fail(
    test_db_engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    storage_dir = tmp_path / "uploads"
    storage = LocalStorageBackend(storage_dir)
    created_ws_ids: list[int] = []
    try:
        user = repo.create_user_and_workspace(
            email="worker-test-uncertain@example.com",
            password_hash=hash_password("Password123!"),
            full_name="Uncertain Tester",
            workspace_name="Uncertain WS",
        )
        created_ws_ids.append(user.workspace_id)
        p_invalid = repo.create_project(user.workspace_id, "Missing Datasets Proj", None)
        j_invalid = repo.create_job(user.workspace_id, p_invalid.project_id, "incremental")

        cfg = WorkerConfig(use_test_db=True, local_storage_dir=storage_dir)
        claimed_invalid = claim_next_job(test_db_engine)
        assert claimed_invalid is not None and claimed_invalid.job_id == j_invalid.job_id
        process_job(test_db_engine, claimed_invalid, cfg)

        invalid_after = repo.get_job(user.workspace_id, p_invalid.project_id, j_invalid.job_id)
        assert invalid_after is not None
        assert invalid_after.status == "failed"
        assert invalid_after.run_id is not None

        # Now create a project with mapped datasets and simulate UncertainCommitError
        p_unc = repo.create_project(user.workspace_id, "Uncertain Proj", None)
        cust_key = f"workspaces/{user.workspace_id}/projects/{p_unc.project_id}/cust.csv"
        ord_key = f"workspaces/{user.workspace_id}/projects/{p_unc.project_id}/ord.csv"
        storage.put_bytes(cust_key, b"customer_id,customer_name,email,signup_date\n1,A,a@b.com,2026-01-01\n")
        storage.put_bytes(ord_key, b"order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price\n1,1,1,1,2026-01-01,1,10\n")
        for ds_type, key in (("customers", cust_key), ("orders", ord_key)):
            repo.create_dataset(
                DatasetRecord(
                    dataset_id=0,
                    workspace_id=user.workspace_id,
                    project_id=p_unc.project_id,
                    dataset_type=ds_type,
                    original_filename=f"{ds_type}.csv",
                    storage_key=key,
                    file_size_bytes=64,
                    row_count=1,
                    status="mapped",
                    detected_columns=[ColumnProfile(name="id", detected_type="integer", empty_count=0)],
                    duplicate_columns=[],
                    sample_records=[],
                    suggested_mapping={},
                    column_mapping={},
                )
            )

        j_unc = repo.create_job(user.workspace_id, p_unc.project_id, "incremental")
        claimed_unc = claim_next_job(test_db_engine)
        assert claimed_unc is not None and claimed_unc.job_id == j_unc.job_id

        def _raise_uncertain(_req):
            raise UncertainCommitError(run_id=999, workspace_id=user.workspace_id, project_id=p_unc.project_id, cause=RuntimeError("lost conn"))

        monkeypatch.setattr("backend.worker.runner.execute_etl_batch", _raise_uncertain)
        process_job(test_db_engine, claimed_unc, cfg)

        unc_after = repo.get_job(user.workspace_id, p_unc.project_id, j_unc.job_id)
        assert unc_after is not None
        # Must NOT be marked failed or reset to queued for blind retry
        assert unc_after.status != "failed"
        assert unc_after.attempt_count == 0
        assert unc_after.claim_token == claimed_unc.claim_token
    finally:
        _cleanup_workspace_data(test_db_engine, created_ws_ids)


def _seed_mapped_project_datasets(
    repo: SqlAlchemyPlatformRepository,
    storage: LocalStorageBackend,
    workspace_id: int,
    project_id: int,
) -> None:
    cust_key = f"workspaces/{workspace_id}/projects/{project_id}/cust.csv"
    ord_key = f"workspaces/{workspace_id}/projects/{project_id}/ord.csv"
    prod_key = f"workspaces/{workspace_id}/projects/{project_id}/prod.csv"
    storage.put_bytes(
        prod_key,
        b"product_id,title,unit_price,stock,source_updated_at\n101,Coffee,12.5,10,2026-01-01T00:00:00Z\n",
    )
    storage.put_bytes(
        cust_key,
        b"customer_id,full_name,email,city,country,segment,signup_date,updated_at\n1,Alice,alice@example.com,Seattle,USA,Consumer,2026-01-01,2026-01-01T00:00:00Z\n",
    )
    storage.put_bytes(
        ord_key,
        b"order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price,discount_amount,order_status,updated_at\n5001,1,1,101,2026-01-05,2,12.5,0.0,completed,2026-01-05T10:00:00Z\n",
    )
    for ds_type, key in (("products", prod_key), ("customers", cust_key), ("orders", ord_key)):
        repo.create_dataset(
            DatasetRecord(
                dataset_id=0,
                workspace_id=workspace_id,
                project_id=project_id,
                dataset_type=ds_type,
                original_filename=f"{ds_type}.csv",
                storage_key=key,
                file_size_bytes=128,
                row_count=1,
                status="mapped",
                detected_columns=[ColumnProfile(name="id", detected_type="integer", empty_count=0)],
                duplicate_columns=[],
                sample_records=[],
                suggested_mapping={},
                column_mapping={},
            )
        )


def test_stale_claim_cannot_overwrite_reclaimed_worker_and_worker_b_succeeds(
    test_db_engine, tmp_path: Path
) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    storage_dir = tmp_path / "uploads"
    storage = LocalStorageBackend(storage_dir)
    created_ws_ids: list[int] = []
    try:
        user = repo.create_user_and_workspace(
            email="worker-test-ownership@example.com",
            password_hash=hash_password("Password123!"),
            full_name="Ownership Tester",
            workspace_name="Ownership WS",
        )
        created_ws_ids.append(user.workspace_id)
        proj = repo.create_project(user.workspace_id, "Ownership Proj", None)
        _seed_mapped_project_datasets(repo, storage, user.workspace_id, proj.project_id)

        job = repo.create_job(user.workspace_id, proj.project_id, "full")

        # Worker A claims job and pauses before TX 1
        claim_a = claim_next_job(test_db_engine, claim_lease_seconds=30)
        assert claim_a is not None
        assert claim_a.claim_token is not None
        assert claim_a.claim_generation == 1
        assert claim_a.attempt_count == 0

        # Simulate Worker A claim expiring
        with test_db_engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE platform.etl_jobs "
                    "SET worker_heartbeat_at = NOW() - INTERVAL '120 seconds' "
                    "WHERE job_id = :job_id"
                ),
                {"job_id": job.job_id},
            )

        # Worker B reclaims the job with a new token and generation=2
        claim_b = claim_next_job(test_db_engine, claim_lease_seconds=30)
        assert claim_b is not None
        assert claim_b.job_id == job.job_id
        assert claim_b.claim_token != claim_a.claim_token
        assert claim_b.claim_generation == 2

        # Worker A resumes and tries to mutate the job -> all must be rejected
        with test_db_engine.begin() as conn:
            dummy_run = start_pipeline_run(
                conn, "pipecraft_retail_etl", "full", "stale-a", user.workspace_id, proj.project_id
            )
            with pytest.raises(JobOwnershipError):
                link_job_to_run(
                    conn,
                    job_id=job.job_id,
                    workspace_id=user.workspace_id,
                    project_id=proj.project_id,
                    run_id=dummy_run,
                    claim_token=claim_a.claim_token,
                    claim_generation=claim_a.claim_generation,
                    increment_attempt=True,
                )
            with pytest.raises(JobOwnershipError):
                update_job_stage(
                    conn,
                    job_id=job.job_id,
                    workspace_id=user.workspace_id,
                    project_id=proj.project_id,
                    stage="transforming",
                    claim_token=claim_a.claim_token,
                    claim_generation=claim_a.claim_generation,
                )
            with pytest.raises(JobOwnershipError):
                complete_job_in_tx(
                    conn,
                    job_id=job.job_id,
                    workspace_id=user.workspace_id,
                    project_id=proj.project_id,
                    status="failed",
                    records_processed=0,
                    records_accepted=0,
                    records_rejected=0,
                    claim_token=claim_a.claim_token,
                    claim_generation=claim_a.claim_generation,
                )

        assert _requeue_job(test_db_engine, claim_a, "stale requeue") is False

        etl_cfg = replace(
            get_settings(),
            raw_data_dir=tmp_path / "raw",
            rejected_data_dir=tmp_path / "rejected",
        )
        cfg = WorkerConfig(use_test_db=True, local_storage_dir=storage_dir)

        # Full process_job on stale claim_a aborts cleanly without touching claim_b
        assert process_job(test_db_engine, claim_a, cfg, etl_settings=etl_cfg) is None
        mid_job = repo.get_job(user.workspace_id, proj.project_id, job.job_id)
        assert mid_job is not None
        assert mid_job.claim_token == claim_b.claim_token
        assert mid_job.claim_generation == 2

        # Worker B completes the job cleanly
        summary = process_job(test_db_engine, claim_b, cfg, etl_settings=etl_cfg)
        assert summary is not None and summary.status == "success"
        done_job = repo.get_job(user.workspace_id, proj.project_id, job.job_id)
        assert done_job is not None
        assert done_job.status == "completed"
        assert done_job.attempt_count == 1
        assert done_job.claim_token is None
    finally:
        _cleanup_workspace_data(test_db_engine, created_ws_ids)


def test_active_project_lease_contention_does_not_exhaust_etl_retries(
    test_db_engine, tmp_path: Path
) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    storage_dir = tmp_path / "uploads"
    storage = LocalStorageBackend(storage_dir)
    created_ws_ids: list[int] = []
    try:
        user = repo.create_user_and_workspace(
            email="worker-test-lease-retry@example.com",
            password_hash=hash_password("Password123!"),
            full_name="Lease Retry Tester",
            workspace_name="Lease Retry WS",
        )
        created_ws_ids.append(user.workspace_id)
        proj = repo.create_project(user.workspace_id, "Lease Contention Proj", None)
        _seed_mapped_project_datasets(repo, storage, user.workspace_id, proj.project_id)

        job = repo.create_job(user.workspace_id, proj.project_id, "full", max_attempts=2)

        # 1. Worker claims job first, then CLI acquires project lease before worker TX 1
        claimed = claim_next_job(test_db_engine, claim_lease_seconds=30)
        assert claimed is not None and claimed.attempt_count == 0

        with test_db_engine.begin() as conn:
            cli_lease = acquire_project_lease(
                conn, user.workspace_id, proj.project_id, owner_type="cli", ttl_seconds=60
            )

        etl_cfg = replace(
            get_settings(),
            raw_data_dir=tmp_path / "raw",
            rejected_data_dir=tmp_path / "rejected",
        )
        cfg = WorkerConfig(use_test_db=True, local_storage_dir=storage_dir)

        # Worker hits LeaseAcquisitionError -> re-queued without consuming ETL attempts
        assert process_job(test_db_engine, claimed, cfg, etl_settings=etl_cfg) is None
        after_contention = repo.get_job(user.workspace_id, proj.project_id, job.job_id)
        assert after_contention is not None
        assert after_contention.status == "queued"
        assert after_contention.attempt_count == 0

        # 2. While CLI lease is active, claim_next_job skips the job (no tight-loop claiming)
        assert claim_next_job(test_db_engine, claim_lease_seconds=30) is None

        # 3. Release CLI lease -> worker claims and succeeds on attempt 1
        with test_db_engine.begin() as conn:
            release_project_lease(conn, cli_lease)

        reclaimed = claim_next_job(test_db_engine, claim_lease_seconds=30)
        assert reclaimed is not None and reclaimed.job_id == job.job_id
        summary = process_job(test_db_engine, reclaimed, cfg, etl_settings=etl_cfg)
        assert summary is not None and summary.status == "success"

        done_job = repo.get_job(user.workspace_id, proj.project_id, job.job_id)
        assert done_job is not None
        assert done_job.status == "completed"
        assert done_job.attempt_count == 1
    finally:
        _cleanup_workspace_data(test_db_engine, created_ws_ids)


def test_genuine_execution_failures_respect_max_attempts(
    test_db_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    storage_dir = tmp_path / "uploads"
    storage = LocalStorageBackend(storage_dir)
    created_ws_ids: list[int] = []
    try:
        user = repo.create_user_and_workspace(
            email="worker-test-max-attempts@example.com",
            password_hash=hash_password("Password123!"),
            full_name="Max Attempts Tester",
            workspace_name="Max Attempts WS",
        )
        created_ws_ids.append(user.workspace_id)
        proj = repo.create_project(user.workspace_id, "Genuine Failure Proj", None)
        _seed_mapped_project_datasets(repo, storage, user.workspace_id, proj.project_id)

        job = repo.create_job(user.workspace_id, proj.project_id, "full", max_attempts=2)

        def _boom(*_args, **_kwargs):
            raise RuntimeError("simulated transformation failure")

        monkeypatch.setattr("src.services.etl_service.run_transformations", _boom)
        etl_cfg = replace(
            get_settings(),
            raw_data_dir=tmp_path / "raw",
            rejected_data_dir=tmp_path / "rejected",
        )
        cfg = WorkerConfig(use_test_db=True, local_storage_dir=storage_dir)

        # Attempt 1 fails -> re-queued with attempt_count=1
        c1 = claim_next_job(test_db_engine, claim_lease_seconds=30)
        assert c1 is not None
        assert process_job(test_db_engine, c1, cfg, etl_settings=etl_cfg) is None
        j_after_1 = repo.get_job(user.workspace_id, proj.project_id, job.job_id)
        assert j_after_1 is not None
        assert j_after_1.status == "queued"
        assert j_after_1.attempt_count == 1

        # Attempt 2 fails -> exhausted max_attempts=2 -> permanently failed
        c2 = claim_next_job(test_db_engine, claim_lease_seconds=30)
        assert c2 is not None
        assert process_job(test_db_engine, c2, cfg, etl_settings=etl_cfg) is None
        j_after_2 = repo.get_job(user.workspace_id, proj.project_id, job.job_id)
        assert j_after_2 is not None
        assert j_after_2.status == "failed"
        assert j_after_2.attempt_count == 2
        assert claim_next_job(test_db_engine, claim_lease_seconds=30) is None
    finally:
        _cleanup_workspace_data(test_db_engine, created_ws_ids)
