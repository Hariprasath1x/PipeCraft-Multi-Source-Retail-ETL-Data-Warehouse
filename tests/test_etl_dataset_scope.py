"""Isolated tests for dataset-scoped ETL execution in etl_service.py and worker handoff."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from backend.app.repositories.platform_repo import JobRecord
from backend.worker.runner import WorkerConfig, process_job
from src.services.etl_service import ETLExecutionRequest, execute_etl_batch


def _write_products_csv(path: Path) -> Path:
    path.write_text(
        "product_id,title,category,unit_price,discount_percentage,rating,stock,brand,availability_status,source_updated_at\n"
        "101,Widget A,Electronics,19.99,5.0,4.5,10,Acme,In Stock,2026-01-01T00:00:00Z\n",
        encoding="utf-8",
    )
    return path


def _write_customers_csv(path: Path) -> Path:
    path.write_text(
        "customer_id,full_name,email,country,signup_date,source_updated_at\n"
        "CUST-1,Alice,alice@example.com,US,2026-01-01,2026-01-01T00:00:00Z\n",
        encoding="utf-8",
    )
    return path


def _write_orders_csv(path: Path) -> Path:
    path.write_text(
        "order_item_id,order_id,customer_id,product_id,order_date,quantity,unit_price,discount,status,updated_at\n"
        "1,ORD-1,CUST-1,101,2026-01-02,2,19.99,0.0,completed,2026-01-02T00:00:00Z\n",
        encoding="utf-8",
    )
    return path


class _FakeConn:
    def __init__(self, dim_customers=None, dim_products=None) -> None:
        self._dim_customers = dim_customers or []
        self._dim_products = dim_products or []

    def execute(self, stmt, params=None):
        sql = str(stmt)
        if "FROM warehouse.dim_customers" in sql:
            return SimpleNamespace(fetchall=lambda: [(c,) for c in self._dim_customers])
        if "FROM warehouse.dim_products" in sql:
            return SimpleNamespace(fetchall=lambda: [(p,) for p in self._dim_products])
        return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None, scalar_one_or_none=lambda: None)


class _FakeBegin:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def __enter__(self):
        return self._conn

    def __exit__(self, *args):
        return False


class _FakeEngine:
    def __init__(self, dim_customers=None, dim_products=None) -> None:
        self.conn = _FakeConn(dim_customers=dim_customers, dim_products=dim_products)

    def begin(self):
        return _FakeBegin(self.conn)

    def dispose(self) -> None:
        pass


def _patch_etl_infra(monkeypatch, engine: _FakeEngine, calls: dict):
    class _FakeHeartbeat:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def raise_if_failed(self):
            pass

    monkeypatch.setattr("src.services.etl_service.get_engine", lambda **kwargs: engine)
    monkeypatch.setattr("src.services.etl_service._LeaseHeartbeatThread", _FakeHeartbeat)
    monkeypatch.setattr(
        "src.services.etl_service.acquire_project_lease",
        lambda conn, **kwargs: SimpleNamespace(fencing_token=1, workspace_id=2, project_id=2),
    )
    monkeypatch.setattr("src.services.etl_service.renew_project_lease", lambda *a, **k: None)
    monkeypatch.setattr("src.services.etl_service.assert_lease_held_in_tx", lambda *a, **k: None)
    monkeypatch.setattr("src.services.etl_service.release_project_lease", lambda *a, **k: None)
    monkeypatch.setattr("src.services.etl_service.start_pipeline_run", lambda *a, **k: 77)
    monkeypatch.setattr("src.services.etl_service.complete_pipeline_run", lambda *a, **k: None)
    monkeypatch.setattr("src.services.etl_service.get_watermark", lambda *a, **k: None)

    def _upsert_wm(conn, source_name, new_wm, **kwargs):
        calls.setdefault("watermarks", []).append(source_name)

    monkeypatch.setattr("src.services.etl_service.upsert_watermark", _upsert_wm)

    def _load_staging(conn, *, products_df, customers_df, orders_df, **kwargs):
        calls["staging"] = {
            "products": len(products_df),
            "customers": len(customers_df),
            "orders": len(orders_df),
        }
        return dict(calls["staging"])

    monkeypatch.setattr("src.services.etl_service.load_staging_tables", _load_staging)

    def _load_warehouse(conn, *, products_df, customers_df, orders_df, **kwargs):
        calls["warehouse"] = {
            "products": len(products_df),
            "customers": len(customers_df),
            "orders": len(orders_df),
        }
        return SimpleNamespace(
            products_upserted=len(products_df),
            customers_upserted=len(customers_df),
            facts_upserted=len(orders_df),
        )

    monkeypatch.setattr("src.services.etl_service.load_warehouse", _load_warehouse)

    def _persist_quality(conn, *, selected_sources, **kwargs):
        calls["quality_sources"] = selected_sources

    monkeypatch.setattr("src.services.etl_service.persist_run_quality", _persist_quality)
    monkeypatch.setattr("src.transform.coordinator.quarantine_records", lambda **kwargs: None)


def test_unsupported_dataset_scope_fails_closed_before_db(monkeypatch) -> None:
    def _fail_engine(**kwargs):
        raise AssertionError("get_engine must not be called for unsupported scope")

    monkeypatch.setattr("src.services.etl_service.get_engine", _fail_engine)

    with pytest.raises(ValueError, match="Unsupported dataset_scope"):
        execute_etl_batch(ETLExecutionRequest(dataset_scope="invalid"))  # type: ignore[arg-type]


def test_products_only_execution_isolates_extract_transform_load_quality_and_watermarks(
    monkeypatch, tmp_path: Path
) -> None:
    calls: dict = {}
    _patch_etl_infra(monkeypatch, _FakeEngine(), calls)

    monkeypatch.setattr(
        "src.services.etl_service.extract_products",
        lambda **kwargs: pytest.fail("DummyJSON extract_products must not be called"),
    )
    monkeypatch.setattr(
        "src.services.etl_service.extract_customers_csv",
        lambda **kwargs: pytest.fail("extract_customers_csv must not be called"),
    )
    monkeypatch.setattr(
        "src.services.etl_service.extract_orders_csv",
        lambda **kwargs: pytest.fail("extract_orders_csv must not be called"),
    )

    products_csv = _write_products_csv(tmp_path / "products.csv")
    summary = execute_etl_batch(
        ETLExecutionRequest(
            workspace_id=2,
            project_id=2,
            mode="full",
            dataset_scope="products",
            products_csv_path=products_csv,
            persist_quality_details=True,
        )
    )

    assert summary.status == "success"
    assert summary.extracted_counts == {"products": 1, "customers": 0, "orders": 0}
    assert summary.warehouse_counts == {"products": 1, "customers": 0, "facts": 0}
    assert calls["staging"] == {"products": 1, "customers": 0, "orders": 0}
    assert calls["warehouse"] == {"products": 1, "customers": 0, "orders": 0}
    assert calls["watermarks"] == ["products"]
    assert calls["quality_sources"] == ("products",)


def test_customers_only_execution_isolates_to_customers(monkeypatch, tmp_path: Path) -> None:
    calls: dict = {}
    _patch_etl_infra(monkeypatch, _FakeEngine(), calls)

    customers_csv = _write_customers_csv(tmp_path / "customers.csv")
    summary = execute_etl_batch(
        ETLExecutionRequest(
            workspace_id=2,
            project_id=2,
            mode="full",
            dataset_scope="customers",
            customers_csv_path=customers_csv,
            customer_column_mapping={"customer_id": "customer_id"},
            persist_quality_details=True,
        )
    )

    assert summary.status == "success"
    assert summary.extracted_counts == {"products": 0, "customers": 1, "orders": 0}
    assert summary.warehouse_counts == {"products": 0, "customers": 1, "facts": 0}
    assert calls["warehouse"] == {"products": 0, "customers": 1, "orders": 0}
    assert "products" not in calls.get("watermarks", [])
    assert "orders" not in calls.get("watermarks", [])
    assert calls["quality_sources"] == ("customers",)


def test_orders_only_respects_existing_dimension_fks_and_leaves_dimensions_untouched(
    monkeypatch, tmp_path: Path
) -> None:
    calls: dict = {}
    # Existing dimension keys allow ORD-1 (CUST-1, 101)
    _patch_etl_infra(monkeypatch, _FakeEngine(dim_customers=["CUST-1"], dim_products=[101]), calls)

    orders_csv = _write_orders_csv(tmp_path / "orders.csv")
    summary = execute_etl_batch(
        ETLExecutionRequest(
            workspace_id=2,
            project_id=2,
            mode="full",
            dataset_scope="orders",
            orders_csv_path=orders_csv,
            order_column_mapping={"order_id": "order_id"},
            persist_quality_details=True,
        )
    )

    assert summary.status == "success"
    assert summary.warehouse_counts == {"products": 0, "customers": 0, "facts": 1}
    assert calls["watermarks"] == ["orders"]
    assert calls["quality_sources"] == ("orders",)

    # Missing FK key (no dim_customers) must reject ORD-1 without creating dimension records
    calls_missing_fk: dict = {}
    _patch_etl_infra(monkeypatch, _FakeEngine(dim_customers=[], dim_products=[101]), calls_missing_fk)
    summary_missing = execute_etl_batch(
        ETLExecutionRequest(
            workspace_id=2,
            project_id=2,
            mode="full",
            dataset_scope="orders",
            orders_csv_path=orders_csv,
            order_column_mapping={"order_id": "order_id"},
            persist_quality_details=True,
        )
    )
    assert summary_missing.rejected_counts["orders"] == 1
    assert summary_missing.warehouse_counts == {"products": 0, "customers": 0, "facts": 0}


def test_default_dataset_scope_is_all_for_backward_compatibility(
    monkeypatch, tmp_path: Path
) -> None:
    calls: dict = {}
    _patch_etl_infra(monkeypatch, _FakeEngine(), calls)

    products_csv = _write_products_csv(tmp_path / "products.csv")
    customers_csv = _write_customers_csv(tmp_path / "customers.csv")
    orders_csv = _write_orders_csv(tmp_path / "orders.csv")

    summary = execute_etl_batch(
        ETLExecutionRequest(
            workspace_id=2,
            project_id=2,
            mode="full",
            products_csv_path=products_csv,
            customers_csv_path=customers_csv,
            orders_csv_path=orders_csv,
            customer_column_mapping={"customer_id": "customer_id"},
            order_column_mapping={"order_id": "order_id"},
            persist_quality_details=True,
        )
    )

    assert summary.status == "success"
    assert calls["warehouse"] == {"products": 1, "customers": 1, "orders": 1}
    assert "products" in calls["watermarks"] and "orders" in calls["watermarks"]
    assert calls["quality_sources"] == ("products", "customers", "orders")


def test_worker_process_job_passes_dataset_scope_to_etl_request(
    monkeypatch, tmp_path: Path
) -> None:
    captured_requests: list[ETLExecutionRequest] = []
    products_csv = _write_products_csv(tmp_path / "products.csv")

    monkeypatch.setattr(
        "backend.worker.runner._resolve_job_inputs",
        lambda *args, **kwargs: (products_csv, {"product_id": "product_id"}, None, None, None, None),
    )

    def _fake_execute(req: ETLExecutionRequest):
        captured_requests.append(req)
        return SimpleNamespace(run_id=1, status="success")

    monkeypatch.setattr("backend.worker.runner.execute_etl_batch", _fake_execute)

    job = JobRecord(
        job_id=5,
        workspace_id=2,
        project_id=2,
        execution_mode="full",
        status="queued",
        current_stage="queued",
        run_id=None,
        records_processed=0,
        records_accepted=0,
        records_rejected=0,
        error_message=None,
        attempt_count=0,
        max_attempts=3,
        worker_heartbeat_at=None,
        created_at=datetime.now(timezone.utc),
        started_at=None,
        finished_at=None,
        dataset_scope="products",
    )

    process_job(_FakeEngine(), job, WorkerConfig(), storage=SimpleNamespace())  # type: ignore[arg-type]

    assert len(captured_requests) == 1
    assert captured_requests[0].dataset_scope == "products"


def test_load_staging_tables_respects_selected_sources() -> None:
    from src.load.staging_loader import (
        load_staging_tables,
        stg_customers_table,
        stg_orders_table,
        stg_products_table,
    )

    class _RecordingConn:
        def __init__(self) -> None:
            self.sqls: list[str] = []

        def execute(self, stmt, params=None):
            self.sqls.append(str(stmt))
            return None

    def _one_row_df(table) -> pd.DataFrame:
        cols = [c.name for c in table.columns if c.name not in {"workspace_id", "project_id"}]
        return pd.DataFrame([{c: 1 for c in cols}])

    prod_df = _one_row_df(stg_products_table)
    cust_df = _one_row_df(stg_customers_table)
    ord_df = _one_row_df(stg_orders_table)

    # 1. Products-only
    conn_p = _RecordingConn()
    res_p = load_staging_tables(
        conn_p, prod_df, cust_df, ord_df, workspace_id=2, project_id=2, selected_sources=("products",)  # type: ignore[arg-type]
    )
    assert res_p == {"products": 1, "customers": 0, "orders": 0}
    assert any("staging.stg_products" in s and "DELETE" in s for s in conn_p.sqls)
    assert any("staging.stg_products" in s and "INSERT" in s for s in conn_p.sqls)
    assert not any("stg_customers" in s or "stg_orders" in s for s in conn_p.sqls)

    # 2. Customers-only
    conn_c = _RecordingConn()
    res_c = load_staging_tables(
        conn_c, prod_df, cust_df, ord_df, workspace_id=2, project_id=2, selected_sources=("customers",)  # type: ignore[arg-type]
    )
    assert res_c == {"products": 0, "customers": 1, "orders": 0}
    assert any("staging.stg_customers" in s for s in conn_c.sqls)
    assert not any("stg_products" in s or "stg_orders" in s for s in conn_c.sqls)

    # 3. Orders-only
    conn_o = _RecordingConn()
    res_o = load_staging_tables(
        conn_o, prod_df, cust_df, ord_df, workspace_id=2, project_id=2, selected_sources=("orders",)  # type: ignore[arg-type]
    )
    assert res_o == {"products": 0, "customers": 0, "orders": 1}
    assert any("staging.stg_orders" in s for s in conn_o.sqls)
    assert not any("stg_products" in s or "stg_customers" in s for s in conn_o.sqls)

    # 4. All-scope
    conn_all = _RecordingConn()
    res_all = load_staging_tables(conn_all, prod_df, cust_df, ord_df, workspace_id=2, project_id=2)  # type: ignore[arg-type]
    assert res_all == {"products": 1, "customers": 1, "orders": 1}
    assert any("stg_products" in s for s in conn_all.sqls)
    assert any("stg_customers" in s for s in conn_all.sqls)
    assert any("stg_orders" in s for s in conn_all.sqls)

    # 5. Empty selected DataFrame clears only its selected table
    conn_empty = _RecordingConn()
    res_empty = load_staging_tables(
        conn_empty,
        pd.DataFrame(),
        cust_df,
        ord_df,
        workspace_id=2,
        project_id=2,
        selected_sources=("products",),  # type: ignore[arg-type]
    )
    assert res_empty == {"products": 0, "customers": 0, "orders": 0}
    assert any("staging.stg_products" in s and "DELETE" in s for s in conn_empty.sqls)
    assert not any("INSERT" in s for s in conn_empty.sqls)
    assert not any("stg_customers" in s or "stg_orders" in s for s in conn_empty.sqls)


@pytest.mark.parametrize("scope", ["products", "orders"])
def test_failed_run_preserves_selected_sources_in_quality_persistence(
    monkeypatch, tmp_path: Path, scope: str
) -> None:
    calls: dict = {}
    _patch_etl_infra(monkeypatch, _FakeEngine(dim_customers=["CUST-1"], dim_products=[101]), calls)

    # Trigger failure after transformation (during staging load, before TX 2 commit)
    def _fail_staging(*args, **kwargs):
        raise RuntimeError("simulated staging failure")

    monkeypatch.setattr("src.services.etl_service.load_staging_tables", _fail_staging)
    monkeypatch.setattr("src.services.etl_service.get_run_status", lambda *a, **k: "running")

    products_csv = _write_products_csv(tmp_path / "products.csv")
    orders_csv = _write_orders_csv(tmp_path / "orders.csv")

    with pytest.raises(RuntimeError, match="simulated staging failure"):
        execute_etl_batch(
            ETLExecutionRequest(
                workspace_id=2,
                project_id=2,
                mode="full",
                dataset_scope=scope,  # type: ignore[arg-type]
                products_csv_path=products_csv if scope == "products" else None,
                orders_csv_path=orders_csv if scope == "orders" else None,
                order_column_mapping={"order_id": "order_id"} if scope == "orders" else None,
                persist_quality_details=True,
            )
        )

    assert calls["quality_sources"] == (scope,)
