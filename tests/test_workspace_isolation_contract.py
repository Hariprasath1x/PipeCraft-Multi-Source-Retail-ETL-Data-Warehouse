"""Unit & contract tests for workspace isolation, lease fencing, and ETL service.

These tests verify SQL contracts, lease fencing, column mapping, and uncertain
commit reconciliation without requiring the Phase 2B-3 database migration.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

from config.settings import get_settings
from src.extract.api_extractor import APIExtractionResult
from src.load.lease_manager import (
    LeaseAcquisitionError,
    LeaseFencingError,
    ProjectLease,
    acquire_project_lease,
    assert_lease_held_in_tx,
    release_project_lease,
    renew_project_lease,
)
from src.load.metadata_loader import (
    JobNotFoundError,
    complete_job_in_tx,
    etl_watermarks_table,
    get_watermark,
    link_job_to_run,
    update_job_stage,
    upsert_watermark,
)
from src.load.staging_loader import load_staging_tables
from src.load.warehouse_loader import _resolve_surrogate_keys, upsert_dim_products, upsert_fact_sales
from src.pipeline import PipelineRunSummary
from src.services.etl_service import (
    ETLExecutionRequest,
    HeartbeatShutdownError,
    UncertainCommitError,
    _LeaseHeartbeatThread,
    execute_etl_batch,
    resolve_lease_timing,
)


class _RecordingConn:
    """Captures compiled PostgreSQL SQL statements and returns scripted rows."""

    def __init__(self, rows: list[Any] | None = None) -> None:
        self.executed_sql: list[str] = []
        self._rows = list(rows or [])

    def execute(self, stmt, params: Any = None):
        compiled = str(
            stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": False},
            )
        )
        self.executed_sql.append(compiled)
        rows = self._rows

        class _Result:
            def fetchone(self):
                return rows.pop(0) if rows else None

            def all(self):
                return list(rows)

            def scalar_one_or_none(self):
                return rows[0] if rows else None

        return _Result()


def test_staging_loader_uses_scoped_delete_not_truncate() -> None:
    conn = _RecordingConn()
    load_staging_tables(
        conn,  # type: ignore[arg-type]
        pd.DataFrame(),
        pd.DataFrame(),
        pd.DataFrame(),
        workspace_id=7,
        project_id=42,
    )
    assert len(conn.executed_sql) == 3
    for sql in conn.executed_sql:
        assert "TRUNCATE" not in sql.upper()
        assert "DELETE FROM staging." in sql
        assert "workspace_id" in sql and "project_id" in sql


def test_warehouse_upserts_and_key_lookup_enforce_workspace_project_scope() -> None:
    conn = _RecordingConn(rows=[(1, 101)])
    df_prod = pd.DataFrame(
        [
            {
                "product_id": 1,
                "title": "Item",
                "category": "cat",
                "brand": "B",
                "sku": "S",
                "unit_price": 10.0,
                "discount_percentage": 0.0,
                "rating": 4.0,
                "stock": 5,
                "availability_status": "In Stock",
                "source_created_at": None,
                "source_updated_at": None,
            }
        ]
    )
    upsert_dim_products(conn, df_prod, workspace_id=3, project_id=9)  # type: ignore[arg-type]
    assert "ON CONFLICT (workspace_id, project_id, product_id) DO UPDATE" in conn.executed_sql[-1]

    df_ord = pd.DataFrame(
        [
            {
                "order_id": "ORD-1",
                "order_item_id": 1,
                "customer_id": "CUST-1",
                "product_id": 1,
                "order_date": datetime(2026, 1, 1, tzinfo=timezone.utc).date(),
                "quantity": 1,
                "unit_price": 10.0,
                "discount_amount": 0.0,
                "net_amount": 10.0,
                "order_status": "completed",
                "updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
            }
        ]
    )
    # _resolve_surrogate_keys expects prod_rows and cust_rows
    conn2 = _RecordingConn(rows=[(1, 101), ("CUST-1", 202)])
    # Use a simple two-step conn for _resolve_surrogate_keys
    class _LookupConn(_RecordingConn):
        def __init__(self):
            super().__init__()
            self._calls = 0

        def execute(self, stmt, params=None):
            super().execute(stmt, params)
            self._calls += 1
            data = [(1, 101)] if self._calls == 1 else [("CUST-1", 202)]

            class _R:
                def all(self):
                    return data

            return _R()

    lookup_conn = _LookupConn()
    upsert_fact_sales(lookup_conn, df_ord, workspace_id=3, project_id=9)  # type: ignore[arg-type]
    assert "dim_products.workspace_id" in lookup_conn.executed_sql[0]
    assert "dim_customers.workspace_id" in lookup_conn.executed_sql[1]
    assert "ON CONFLICT ON CONSTRAINT uq_fact_sales_ws_proj_order_item" in lookup_conn.executed_sql[2]


def test_metadata_watermarks_scoped_by_workspace_and_project() -> None:
    conn = _RecordingConn()
    get_watermark(conn, "orders", workspace_id=4, project_id=12)  # type: ignore[arg-type]
    assert "etl_watermarks.workspace_id" in conn.executed_sql[-1]
    assert "etl_watermarks.project_id" in conn.executed_sql[-1]

    upsert_watermark(
        conn,  # type: ignore[arg-type]
        "orders",
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        workspace_id=4,
        project_id=12,
    )
    assert "ON CONFLICT (workspace_id, project_id, pipeline_name) DO UPDATE" in conn.executed_sql[-1]


def test_lease_manager_fencing_acquire_renew_assert_and_release() -> None:
    # Acquire succeeds with returned fencing_token=2
    conn_ok = _RecordingConn(rows=[(2,)])
    lease = acquire_project_lease(conn_ok, workspace_id=2, project_id=5, owner_type="worker")  # type: ignore[arg-type]
    assert lease.fencing_token == 2
    assert "fencing_token" in conn_ok.executed_sql[-1]

    # Acquire fails when 0 rows returned (unexpired lease held)
    with pytest.raises(LeaseAcquisitionError):
        acquire_project_lease(_RecordingConn(rows=[]), workspace_id=2, project_id=5, owner_type="cli")  # type: ignore[arg-type]

    # Renew succeeds when active & matching; fails when expired or reassigned
    conn_renew_ok = _RecordingConn(rows=[(2,)])
    renew_project_lease(conn_renew_ok, lease)  # type: ignore[arg-type]
    assert "expires_at    > NOW()" in conn_renew_ok.executed_sql[-1]

    with pytest.raises(LeaseFencingError):
        renew_project_lease(_RecordingConn(rows=[]), lease)  # type: ignore[arg-type]

    # In-tx FOR SHARE assertion raises LeaseFencingError when stale
    conn_stale = _RecordingConn(rows=[])
    with pytest.raises(LeaseFencingError):
        assert_lease_held_in_tx(conn_stale, lease)  # type: ignore[arg-type]
    assert "FOR SHARE" in conn_stale.executed_sql[-1]

    # Release checks both owner_token and fencing_token
    conn_rel = _RecordingConn()
    release_project_lease(conn_rel, lease)  # type: ignore[arg-type]
    assert "owner_token" in conn_rel.executed_sql[-1]
    assert "fencing_token" in conn_rel.executed_sql[-1]


def test_execute_etl_batch_resolves_uncertain_commit_without_marking_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = replace(
        get_settings(),
        raw_data_dir=tmp_path / "raw",
        rejected_data_dir=tmp_path / "rejected",
    )
    cust_csv = tmp_path / "customers.csv"
    cust_csv.write_text(
        "c_id,c_name,c_email,c_signup\n"
        "CUST-1,Aarav,aarav@example.com,2024-05-01\n",
        encoding="utf-8",
    )
    ord_csv = tmp_path / "orders.csv"
    ord_csv.write_text(
        "order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price,discount_amount,order_status,updated_at\n"
        "ORD-1,1,CUST-1,1,2026-01-15,1,10.0,0.0,completed,2026-01-15T10:00:00+00:00\n",
        encoding="utf-8",
    )

    class _FakeEngine:
        def __init__(self) -> None:
            self.tx_count = 0

        @contextmanager
        def begin(self):
            self.tx_count += 1
            yield object()
            # Simulate network drop right on TX 2 COMMIT (tx #5: tx1, wm, hb1, hb2, tx2)
            if self.tx_count == 5:
                raise OperationalError("COMMIT", {}, Exception("lost connection on commit"))

        def dispose(self) -> None:
            return None

    fake_engine = _FakeEngine()
    monkeypatch.setattr("src.services.etl_service.get_engine", lambda **_kw: fake_engine)
    monkeypatch.setattr(
        "src.services.etl_service.acquire_project_lease",
        lambda *_a, **_kw: ProjectLease(2, 9, "worker", "tok", 1),
    )
    monkeypatch.setattr("src.services.etl_service.start_pipeline_run", lambda *_a, **_kw: 77)
    monkeypatch.setattr("src.services.etl_service.get_watermark", lambda *_a, **_kw: None)
    monkeypatch.setattr("src.services.etl_service.renew_project_lease", lambda *_a, **_kw: None)
    monkeypatch.setattr("src.services.etl_service.assert_lease_held_in_tx", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "src.services.etl_service.load_staging_tables",
        lambda *_a, **_kw: {"products": 1, "customers": 1, "orders": 1},
    )
    monkeypatch.setattr(
        "src.services.etl_service.load_warehouse",
        lambda *_a, **_kw: type("W", (), {"products_upserted": 1, "customers_upserted": 1, "facts_upserted": 1})(),
    )
    monkeypatch.setattr("src.services.etl_service.upsert_watermark", lambda *_a, **_kw: None)
    monkeypatch.setattr("src.services.etl_service.complete_pipeline_run", lambda *_a, **_kw: None)
    monkeypatch.setattr("src.services.etl_service.release_project_lease", lambda *_a, **_kw: None)
    # Simulate that TX 2 actually committed on PostgreSQL before the connection dropped
    monkeypatch.setattr("src.services.etl_service.get_run_status", lambda *_a, **_kw: "success")
    monkeypatch.setattr(
        "src.services.etl_service.extract_products",
        lambda settings=None: APIExtractionResult(
            records=[{"id": 1, "title": "P", "category": "c", "brand": "B", "price": 10.0, "stock": 5}],
            snapshot_path=tmp_path / "raw" / "p.json",
            total_reported=1,
        ),
    )

    summary = execute_etl_batch(
        ETLExecutionRequest(
            workspace_id=2,
            project_id=9,
            mode="incremental",
            owner_type="worker",
            settings=cfg,
            customers_csv_path=cust_csv,
            orders_csv_path=ord_csv,
            customer_column_mapping={
                "customer_id": "c_id",
                "full_name": "c_name",
                "email": "c_email",
                "signup_date": "c_signup",
            },
        )
    )
    assert summary.status == "success"
    assert summary.run_id == 77
    assert summary.fencing_token == 1


def test_uncertain_commit_rolled_back_marks_failed_and_unverified_raises_uncertain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = replace(
        get_settings(),
        raw_data_dir=tmp_path / "raw",
        rejected_data_dir=tmp_path / "rejected",
    )
    cust_csv = tmp_path / "customers.csv"
    cust_csv.write_text(
        "customer_id,full_name,email,city,country,segment,signup_date\n"
        "CUST-1,Aarav,aarav@example.com,Pune,India,Retail,2024-05-01\n",
        encoding="utf-8",
    )
    ord_csv = tmp_path / "orders.csv"
    ord_csv.write_text(
        "order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price,discount_amount,order_status,updated_at\n"
        "ORD-1,1,CUST-1,1,2026-01-15,1,10.0,0.0,completed,2026-01-15T10:00:00+00:00\n",
        encoding="utf-8",
    )

    class _FakeEngine:
        def __init__(self, fail_on_reconcile: bool = False) -> None:
            self.tx_count = 0
            self.fail_on_reconcile = fail_on_reconcile

        @contextmanager
        def begin(self):
            self.tx_count += 1
            if self.fail_on_reconcile and self.tx_count == 6:
                raise OperationalError("SELECT", {}, Exception("DB unreachable during reconciliation"))
            yield object()
            if self.tx_count == 5:
                raise OperationalError("COMMIT", {}, Exception("lost connection on commit"))

        def dispose(self) -> None:
            return None

    recorded_completions: list[str] = []
    monkeypatch.setattr(
        "src.services.etl_service.acquire_project_lease",
        lambda *_a, **_kw: ProjectLease(2, 9, "worker", "tok", 1),
    )
    monkeypatch.setattr("src.services.etl_service.start_pipeline_run", lambda *_a, **_kw: 88)
    monkeypatch.setattr("src.services.etl_service.get_watermark", lambda *_a, **_kw: None)
    monkeypatch.setattr("src.services.etl_service.renew_project_lease", lambda *_a, **_kw: None)
    monkeypatch.setattr("src.services.etl_service.assert_lease_held_in_tx", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "src.services.etl_service.load_staging_tables",
        lambda *_a, **_kw: {"products": 1, "customers": 1, "orders": 1},
    )
    monkeypatch.setattr(
        "src.services.etl_service.load_warehouse",
        lambda *_a, **_kw: type("W", (), {"products_upserted": 1, "customers_upserted": 1, "facts_upserted": 1})(),
    )
    monkeypatch.setattr("src.services.etl_service.upsert_watermark", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "src.services.etl_service.complete_pipeline_run",
        lambda *_a, **kw: recorded_completions.append(kw["status"]),
    )
    monkeypatch.setattr("src.services.etl_service.release_project_lease", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "src.services.etl_service.extract_products",
        lambda settings=None: APIExtractionResult(
            records=[{"id": 1, "title": "P", "category": "c", "brand": "B", "price": 10.0, "stock": 5}],
            snapshot_path=tmp_path / "raw" / "p.json",
            total_reported=1,
        ),
    )

    # Case 2: TX2 rolled back (status='running') -> safe to mark failed
    monkeypatch.setattr("src.services.etl_service.get_engine", lambda **_kw: _FakeEngine(False))
    monkeypatch.setattr("src.services.etl_service.get_run_status", lambda *_a, **_kw: "running")
    with pytest.raises(OperationalError):
        execute_etl_batch(
            ETLExecutionRequest(
                workspace_id=2,
                project_id=9,
                customers_csv_path=cust_csv,
                orders_csv_path=ord_csv,
            )
        )
    assert recorded_completions[-1] == "failed"

    # Case 3: Reconciliation DB unreachable -> must raise UncertainCommitError and NOT mark failed
    recorded_completions.clear()
    monkeypatch.setattr("src.services.etl_service.get_engine", lambda **_kw: _FakeEngine(True))
    with pytest.raises(UncertainCommitError) as exc_info:
        execute_etl_batch(
            ETLExecutionRequest(
                workspace_id=2,
                project_id=9,
                customers_csv_path=cust_csv,
                orders_csv_path=ord_csv,
            )
        )
    assert exc_info.value.run_id == 88
    assert "failed" not in recorded_completions


def test_lease_heartbeat_thread_renews_and_propagates_fencing_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    calls = 0

    class _HbEngine:
        @contextmanager
        def begin(self):
            yield object()

    def _fake_renew(_conn, _lease, ttl_seconds=300):
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise LeaseFencingError("stale lease")

    monkeypatch.setattr("src.services.etl_service.renew_project_lease", _fake_renew)
    lease = ProjectLease(1, 1, "cli", "tok", 1)
    hb = _LeaseHeartbeatThread(_HbEngine(), lease, ttl_seconds=60, interval_seconds=0.02)
    hb.start()
    time.sleep(0.1)
    hb.stop()
    # Repeated stop calls remain safe
    hb.stop()
    assert calls >= 2
    with pytest.raises(LeaseFencingError):
        hb.raise_if_failed()


def test_heartbeat_stop_raises_when_thread_hung_and_waits_when_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    in_renew = threading.Event()
    release_renew = threading.Event()

    class _HbEngine:
        @contextmanager
        def begin(self):
            yield object()

    def _slow_renew(_conn, _lease, ttl_seconds=300):
        in_renew.set()
        release_renew.wait(timeout=2.0)

    monkeypatch.setattr("src.services.etl_service.renew_project_lease", _slow_renew)
    lease = ProjectLease(1, 1, "cli", "tok", 1)

    # Hung thread exceeds bounded join_timeout_seconds -> raises HeartbeatShutdownError
    hb_hung = _LeaseHeartbeatThread(
        _HbEngine(), lease, ttl_seconds=60, interval_seconds=0.01, join_timeout_seconds=0.05
    )
    hb_hung.start()
    assert in_renew.wait(timeout=1.0)
    with pytest.raises(HeartbeatShutdownError, match="did not terminate"):
        hb_hung.stop()
    release_renew.set()
    hb_hung.stop()  # completes cleanly once unblocked


@pytest.mark.parametrize(
    ("ttl", "interval"),
    [
        (0, None),
        (-5, None),
        (10, 0.0),
        (10, -1.0),
        (10, 10.0),
        (10, 15.0),
    ],
)
def test_execute_etl_batch_rejects_invalid_lease_timing_before_db(
    ttl: int,
    interval: float | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False

    def _should_not_run(**_kw):
        nonlocal called
        called = True
        raise AssertionError("get_engine must not be called for invalid timing")

    monkeypatch.setattr("src.services.etl_service.get_engine", _should_not_run)
    with pytest.raises(ValueError):
        execute_etl_batch(
            ETLExecutionRequest(
                lease_ttl_seconds=ttl,
                heartbeat_interval_seconds=interval,
            )
        )
    assert called is False


def test_resolve_lease_timing_valid_explicit_and_default_intervals() -> None:
    assert resolve_lease_timing(300, 30.0) == 30.0
    assert resolve_lease_timing(1, None) < 1.0
    assert resolve_lease_timing(300, None) == 100.0


def test_job_updates_raise_when_zero_rows_affected() -> None:
    class _ZeroRowConn:
        def execute(self, _stmt, _params=None):
            return type("R", (), {"rowcount": 0})()

    conn = _ZeroRowConn()
    with pytest.raises(JobNotFoundError):
        link_job_to_run(conn, 99, 1, 1, 10)  # type: ignore[arg-type]
    with pytest.raises(JobNotFoundError):
        update_job_stage(conn, 99, 1, 1, "loading")  # type: ignore[arg-type]
    with pytest.raises(JobNotFoundError):
        complete_job_in_tx(conn, 99, 1, 1, "completed", 1, 1, 0)  # type: ignore[arg-type]


def test_pipeline_run_summary_preserves_cli_backward_compatibility() -> None:
    summary = PipelineRunSummary(
        run_id=1,
        run_code="run_cli",
        status="success",
        mode="incremental",
        extracted_counts={"products": 1},
        valid_counts={"products": 1},
        rejected_counts={"products": 0},
        staging_counts={"products": 1},
        warehouse_counts={"products": 1},
        quarantine_paths={"products": None},
        watermarks={"products": None},
    )
    assert summary.workspace_id == 1
    assert summary.project_id == 1
