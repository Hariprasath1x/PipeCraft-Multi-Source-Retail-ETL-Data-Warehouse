"""Integration tests for Phase 4C Data Quality persistence, APIs, and isolation on pipecraft_test."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from backend.app.config import get_backend_settings
from backend.app.dependencies import get_platform_repo, get_storage_backend
from backend.app.main import create_app
from backend.app.repositories.platform_repo import InMemoryPlatformRepository
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository
from backend.app.storage.local import LocalStorageBackend
from backend.worker.runner import ETLWorker, WorkerConfig
from config.settings import get_settings
from src.load.quality_loader import persist_run_quality
from src.transform.coordinator import run_transformations
from tests.test_worker_and_jobs import _cleanup_workspace_data, _upload_and_map_csv


def _cleanup_quality_workspaces(engine, workspace_ids: list[int]) -> None:
    if not workspace_ids:
        return
    with engine.begin() as conn:
        for ws_id in workspace_ids:
            conn.execute(
                text("DELETE FROM platform.etl_rejected_records WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.etl_run_source_quality WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
    _cleanup_workspace_data(engine, workspace_ids)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM platform.users WHERE email LIKE 'dq-test-%@example.com'"))


def test_quality_memory_mode_returns_503_and_requires_auth() -> None:
    mem_repo = InMemoryPlatformRepository()
    settings = replace(get_backend_settings(), platform_persistence="memory")
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: mem_repo

    with TestClient(app) as client:
        assert client.get("/api/v1/projects/1/quality/runs").status_code == 401
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "dq-mem@example.com",
                "password": "Password123!",
                "full_name": "DQ Mem",
                "workspace_name": "DQ Mem WS",
            },
        )
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        proj_id = client.post(
            "/api/v1/projects", headers=headers, json={"name": "DQ Mem Proj"}
        ).json()["project_id"]

        res = client.get(f"/api/v1/projects/{proj_id}/quality/runs", headers=headers)
        assert res.status_code == 503
        assert res.json()["detail"]["code"] == "QUALITY_UNAVAILABLE"


def test_worker_etl_persists_quality_rejected_records_and_downloads(
    test_db_engine, tmp_path: Path
) -> None:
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
                    "email": "dq-test-a@example.com",
                    "password": "Password123!",
                    "full_name": "DQ User A",
                    "workspace_name": "DQ WS A",
                },
            )
            created_ws_ids.append(reg_a.json()["user"]["workspace_id"])
            headers_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}

            reg_b = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "dq-test-b@example.com",
                    "password": "Password123!",
                    "full_name": "DQ User B",
                    "workspace_name": "DQ WS B",
                },
            )
            created_ws_ids.append(reg_b.json()["user"]["workspace_id"])
            headers_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

            proj_a1 = client.post(
                "/api/v1/projects", headers=headers_a, json={"name": "DQ Proj A1"}
            ).json()["project_id"]
            proj_a2 = client.post(
                "/api/v1/projects", headers=headers_a, json={"name": "DQ Proj A2"}
            ).json()["project_id"]

            products_csv = (
                "product_id,title,category,brand,sku,unit_price,discount_percentage,rating,stock,availability_status,source_updated_at\n"
                "101,Coffee Beans,Groceries,RoastCo,SKU-101,15.50,10,4.8,25,In Stock,2026-01-01T00:00:00Z\n"
            ).encode()
            customers_csv = (
                "customer_id,full_name,email,city,country,segment,signup_date,updated_at\n"
                "1,Alice Valid,alice@example.com,Seattle,USA,Consumer,2025-12-01,2026-01-01T00:00:00Z\n"
                "2,Bob NoEmail,,Seattle,USA,Consumer,2025-12-01,2026-01-01T00:00:00Z\n"
                "3,Cara BadDate,cara@example.com,Seattle,USA,Consumer,not-a-date,2026-01-01T00:00:00Z\n"
            ).encode()
            orders_csv = (
                "order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price,discount_amount,order_status,updated_at\n"
                "5001,1,1,101,2026-01-05,2,15.50,1.00,completed,2026-01-05T12:00:00Z\n"
                "5002,1,1,101,2026-01-05,-3,15.50,0.00,completed,2026-01-05T12:00:00Z\n"
            ).encode()

            _upload_and_map_csv(
                client,
                headers_a,
                proj_a1,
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
                proj_a1,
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
                proj_a1,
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

            job_res = client.post(
                f"/api/v1/projects/{proj_a1}/jobs",
                headers=headers_a,
                json={"execution_mode": "full"},
            )
            assert job_res.status_code == 201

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

            runs_res = client.get(f"/api/v1/projects/{proj_a1}/quality/runs", headers=headers_a)
            assert runs_res.status_code == 200
            runs = runs_res.json()
            assert len(runs) == 1
            run = runs[0]
            assert run["status"] == "success"
            assert run["records_rejected"] == 3
            by_src = {s["source_name"]: s for s in run["sources"]}
            assert by_src["products"]["rejected_count"] == 0
            assert by_src["products"]["has_artifact"] is False
            assert by_src["customers"]["rejected_count"] == 2
            assert by_src["customers"]["has_artifact"] is True
            assert by_src["orders"]["rejected_count"] == 1
            assert by_src["orders"]["has_artifact"] is True

            run_id = run["run_id"]
            # Paginated rejected records filtered by source_name
            rej_res = client.get(
                f"/api/v1/projects/{proj_a1}/quality/runs/{run_id}/rejected?source_name=customers&page=1&page_size=1",
                headers=headers_a,
            )
            assert rej_res.status_code == 200
            assert rej_res.json()["total"] == 2
            assert rej_res.json()["total_pages"] == 2
            assert len(rej_res.json()["items"]) == 1

            # Artifact download succeeds for customers, 404 for products (no rejected rows)
            dl_cust = client.get(
                f"/api/v1/projects/{proj_a1}/quality/runs/{run_id}/download?source_name=customers",
                headers=headers_a,
            )
            assert dl_cust.status_code == 200
            assert "text/csv" in dl_cust.headers["content-type"]
            assert "Bob NoEmail" in dl_cust.text

            dl_prod = client.get(
                f"/api/v1/projects/{proj_a1}/quality/runs/{run_id}/download?source_name=products",
                headers=headers_a,
            )
            assert dl_prod.status_code == 404

            # Same-workspace cross-project isolation (Proj A2 cannot read Proj A1's run/download)
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a2}/quality/runs/{run_id}", headers=headers_a
                ).status_code
                == 404
            )
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a2}/quality/runs/{run_id}/download?source_name=customers",
                    headers=headers_a,
                ).status_code
                == 404
            )

            # Cross-workspace isolation (User B cannot access Proj A1)
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/quality/runs", headers=headers_b
                ).status_code
                == 404
            )
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/quality/runs/{run_id}/download?source_name=customers",
                    headers=headers_b,
                ).status_code
                == 404
            )
    finally:
        _cleanup_quality_workspaces(test_db_engine, created_ws_ids)


def test_failed_etl_run_persists_partial_quality_and_idempotent_upsert(
    test_db_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
            reg = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "dq-test-fail@example.com",
                    "password": "Password123!",
                    "full_name": "DQ Fail User",
                    "workspace_name": "DQ Fail WS",
                },
            )
            ws_id = reg.json()["user"]["workspace_id"]
            created_ws_ids.append(ws_id)
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            proj_id = client.post(
                "/api/v1/projects", headers=headers, json={"name": "DQ Fail Proj"}
            ).json()["project_id"]

            _upload_and_map_csv(
                client,
                headers,
                proj_id,
                "products",
                "products.csv",
                b"product_id,title,unit_price,stock\n101,Bean,15,10\n",
                {"product_id": "product_id", "title": "title", "unit_price": "unit_price", "stock": "stock"},
            )
            _upload_and_map_csv(
                client,
                headers,
                proj_id,
                "customers",
                "customers.csv",
                b"customer_id,full_name,email,city,country,segment,signup_date\n1,Alice,a@b.com,S,US,C,2026-01-01\n2,Bad,,S,US,C,2026-01-01\n",
                {
                    "customer_id": "customer_id",
                    "full_name": "full_name",
                    "email": "email",
                    "signup_date": "signup_date",
                    "city": "city",
                    "country": "country",
                    "segment": "segment",
                },
            )
            _upload_and_map_csv(
                client,
                headers,
                proj_id,
                "orders",
                "orders.csv",
                b"order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price\n5001,1,1,101,2026-01-05,1,15\n",
                {
                    "order_id": "order_id",
                    "order_item_id": "order_item_id",
                    "customer_id": "customer_id",
                    "product_id": "product_id",
                    "order_date": "order_date",
                    "quantity": "quantity",
                    "unit_price": "unit_price",
                },
            )

            client.post(
                f"/api/v1/projects/{proj_id}/jobs",
                headers=headers,
                json={"execution_mode": "full"},
            )

            def _fail_wh(*_args, **_kwargs):
                raise RuntimeError("simulated warehouse failure")

            monkeypatch.setattr("src.services.etl_service.load_warehouse", _fail_wh)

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

            runs = client.get(f"/api/v1/projects/{proj_id}/quality/runs", headers=headers).json()
            assert len(runs) == 1
            assert runs[0]["status"] == "failed"
            assert runs[0]["records_rejected"] == 1
            assert len(runs[0]["sources"]) == 3

            # Verify idempotent re-persistence for same run_id does not duplicate rows
            import pandas as pd

            batch = run_transformations(
                raw_products=[{"id": 101, "title": "Bean", "price": 15, "stock": 10, "category": "g", "brand": "b"}],
                raw_customers_df=pd.DataFrame(
                    [
                        {"customer_id": "1", "full_name": "Alice", "email": "a@b.com", "city": "S", "country": "US", "segment": "C", "signup_date": "2026-01-01"},
                        {"customer_id": "2", "full_name": "Bad", "email": "", "city": "S", "country": "US", "segment": "C", "signup_date": "2026-01-01"},
                    ]
                ),
                raw_orders_df=pd.DataFrame(
                    [{"order_id": "5001", "order_item_id": 1, "customer_id": "1", "product_id": 101, "order_date": "2026-01-05", "quantity": 1, "unit_price": 15, "discount_amount": 0.0, "order_status": "completed"}]
                ),
                rejected_dir=tmp_path / "rejected2",
                settings=etl_cfg,
            )
            with test_db_engine.begin() as conn:
                persist_run_quality(
                    conn,
                    workspace_id=ws_id,
                    project_id=proj_id,
                    run_id=runs[0]["run_id"],
                    job_id=None,
                    batch=batch,
                )
            rej = client.get(
                f"/api/v1/projects/{proj_id}/quality/runs/{runs[0]['run_id']}/rejected",
                headers=headers,
            ).json()
            assert rej["total"] == 1
    finally:
        _cleanup_quality_workspaces(test_db_engine, created_ws_ids)


def test_interleaved_source_row_numbers_preserved_across_all_sources(
    test_db_engine, tmp_path: Path
) -> None:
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
            reg = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "dq-test-rownum@example.com",
                    "password": "Password123!",
                    "full_name": "DQ RowNum",
                    "workspace_name": "DQ RowNum WS",
                },
            )
            created_ws_ids.append(reg.json()["user"]["workspace_id"])
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            proj_id = client.post(
                "/api/v1/projects", headers=headers, json={"name": "RowNum Proj"}
            ).json()["project_id"]

            # Interleaved 1=valid, 2=rejected, 3=valid, 4=rejected across all 3 sources
            products_csv = (
                "product_id,title,unit_price,stock\n"
                "101,Valid Prod 1,10.0,5\n"
                "102,Bad Price Prod,-5.0,5\n"
                "103,Valid Prod 3,20.0,8\n"
                ",Missing ID Prod,15.0,3\n"
            ).encode()
            customers_csv = (
                "customer_id,full_name,email,city,country,segment,signup_date\n"
                "C1,Valid Cust 1,c1@example.com,Seattle,USA,Consumer,2026-01-01\n"
                "C2,Bad Cust 2,,Seattle,USA,Consumer,2026-01-01\n"
                "C3,Valid Cust 3,c3@example.com,Seattle,USA,Consumer,2026-01-02\n"
                "C4,Bad Cust 4,c4@example.com,Seattle,USA,Consumer,invalid-date\n"
            ).encode()
            orders_csv = (
                "order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price\n"
                "O1,1,C1,101,2026-01-05,1,10.0\n"
                "O2,1,C1,101,2026-01-05,-2,10.0\n"
                "O3,1,C3,103,2026-01-06,2,20.0\n"
                "O4,1,UNKNOWN,101,2026-01-06,1,10.0\n"
            ).encode()

            _upload_and_map_csv(
                client,
                headers,
                proj_id,
                "products",
                "products.csv",
                products_csv,
                {"product_id": "product_id", "title": "title", "unit_price": "unit_price", "stock": "stock"},
            )
            _upload_and_map_csv(
                client,
                headers,
                proj_id,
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
                },
            )
            _upload_and_map_csv(
                client,
                headers,
                proj_id,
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
                },
            )

            assert (
                client.post(
                    f"/api/v1/projects/{proj_id}/jobs",
                    headers=headers,
                    json={"execution_mode": "full"},
                ).status_code
                == 201
            )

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

            runs = client.get(f"/api/v1/projects/{proj_id}/quality/runs", headers=headers).json()
            assert len(runs) == 1
            run_id = runs[0]["run_id"]

            import csv
            import io

            for source_name in ("products", "customers", "orders"):
                rej = client.get(
                    f"/api/v1/projects/{proj_id}/quality/runs/{run_id}/rejected?source_name={source_name}",
                    headers=headers,
                ).json()
                assert rej["total"] == 2
                assert [item["row_number"] for item in rej["items"]] == [2, 4]
                for item in rej["items"]:
                    assert "source_row_number" not in item["raw_record"]
                    assert "rejection_reasons" not in item["raw_record"]

                dl = client.get(
                    f"/api/v1/projects/{proj_id}/quality/runs/{run_id}/download?source_name={source_name}",
                    headers=headers,
                )
                assert dl.status_code == 200
                rows = list(csv.DictReader(io.StringIO(dl.text)))
                assert [int(r["row_number"]) for r in rows] == [2, 4]
                assert "source_row_number" not in rows[0]
    finally:
        _cleanup_quality_workspaces(test_db_engine, created_ws_ids)
