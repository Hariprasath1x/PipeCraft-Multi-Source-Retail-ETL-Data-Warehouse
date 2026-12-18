"""Isolated unit tests for worker-side dataset_scope resolution in _resolve_job_inputs()."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.repositories.platform_repo import JobRecord
from backend.app.storage.base import StorageObjectNotFoundError
from backend.worker.runner import JobValidationError, _resolve_job_inputs


def _make_job(dataset_scope: str = "all", *, workspace_id: int = 2, project_id: int = 2) -> JobRecord:
    return JobRecord(
        job_id=10,
        workspace_id=workspace_id,
        project_id=project_id,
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
        dataset_scope=dataset_scope,  # type: ignore[arg-type]
    )


def _make_dataset_row(
    dataset_id: int,
    dataset_type: str,
    status: str = "mapped",
    *,
    workspace_id: int = 2,
    project_id: int = 2,
) -> SimpleNamespace:
    return SimpleNamespace(
        dataset_id=dataset_id,
        workspace_id=workspace_id,
        project_id=project_id,
        dataset_type=dataset_type,
        original_filename=f"{dataset_type}.csv",
        storage_key=f"ws/{workspace_id}/proj/{project_id}/{dataset_type}_{dataset_id}.csv",
        file_size_bytes=100,
        row_count=5,
        status=status,
        detected_columns_json=[],
        duplicate_columns_json=[],
        sample_records_json=[],
        suggested_mapping_json={},
        column_mapping_json={"col": "col"},
        created_at=datetime.now(timezone.utc),
    )


class _FakeEngine:
    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self._rows = rows

    def connect(self):
        rows = self._rows

        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, stmt):
                return SimpleNamespace(all=lambda: rows)

        return _Conn()


class _FakeStorage:
    def __init__(self, *, missing_keys: set[str] | None = None) -> None:
        self.downloaded_keys: list[str] = []
        self._missing_keys = missing_keys or set()

    def download_to_path(self, storage_key: str, target: Path) -> Path:
        self.downloaded_keys.append(storage_key)
        if storage_key in self._missing_keys:
            raise StorageObjectNotFoundError(f"missing: {storage_key}")
        target.write_text("id\n1\n", encoding="utf-8")
        return target


def test_products_only_succeeds_with_only_mapped_products(tmp_path: Path) -> None:
    engine = _FakeEngine([_make_dataset_row(1, "products", "mapped")])
    storage = _FakeStorage()

    p_path, p_map, c_path, c_map, o_path, o_map = _resolve_job_inputs(
        engine, _make_job("products"), storage, tmp_path  # type: ignore[arg-type]
    )

    assert p_path == tmp_path / "products.csv"
    assert p_map == {"col": "col"}
    assert c_path is None and c_map is None
    assert o_path is None and o_map is None
    assert storage.downloaded_keys == ["ws/2/proj/2/products_1.csv"]


def test_products_only_does_not_download_customers_or_orders_when_present(tmp_path: Path) -> None:
    engine = _FakeEngine(
        [
            _make_dataset_row(1, "products", "mapped"),
            _make_dataset_row(2, "customers", "mapped"),
            _make_dataset_row(3, "orders", "mapped"),
        ]
    )
    storage = _FakeStorage()

    p_path, _, c_path, _, o_path, _ = _resolve_job_inputs(
        engine, _make_job("products"), storage, tmp_path  # type: ignore[arg-type]
    )

    assert p_path is not None
    assert c_path is None
    assert o_path is None
    assert storage.downloaded_keys == ["ws/2/proj/2/products_1.csv"]


def test_products_only_succeeds_when_customers_and_orders_unmapped(tmp_path: Path) -> None:
    engine = _FakeEngine(
        [
            _make_dataset_row(1, "products", "mapped"),
            _make_dataset_row(2, "customers", "uploaded"),
            _make_dataset_row(3, "orders", "uploaded"),
        ]
    )
    storage = _FakeStorage()

    p_path, _, c_path, _, o_path, _ = _resolve_job_inputs(
        engine, _make_job("products"), storage, tmp_path  # type: ignore[arg-type]
    )

    assert p_path is not None
    assert c_path is None
    assert o_path is None


def test_customers_only_succeeds_with_only_mapped_customers(tmp_path: Path) -> None:
    engine = _FakeEngine([_make_dataset_row(2, "customers", "mapped")])
    storage = _FakeStorage()

    p_path, p_map, c_path, c_map, o_path, o_map = _resolve_job_inputs(
        engine, _make_job("customers"), storage, tmp_path  # type: ignore[arg-type]
    )

    assert p_path is None and p_map is None
    assert c_path == tmp_path / "customers.csv"
    assert c_map == {"col": "col"}
    assert o_path is None and o_map is None
    assert storage.downloaded_keys == ["ws/2/proj/2/customers_2.csv"]


def test_orders_only_succeeds_with_only_mapped_orders(tmp_path: Path) -> None:
    engine = _FakeEngine([_make_dataset_row(3, "orders", "mapped")])
    storage = _FakeStorage()

    p_path, p_map, c_path, c_map, o_path, o_map = _resolve_job_inputs(
        engine, _make_job("orders"), storage, tmp_path  # type: ignore[arg-type]
    )

    assert p_path is None and p_map is None
    assert c_path is None and c_map is None
    assert o_path == tmp_path / "orders.csv"
    assert o_map == {"col": "col"}
    assert storage.downloaded_keys == ["ws/2/proj/2/orders_3.csv"]


def test_all_scope_requires_mapped_customers_and_orders(tmp_path: Path) -> None:
    engine = _FakeEngine([_make_dataset_row(1, "products", "mapped")])
    storage = _FakeStorage()

    with pytest.raises(JobValidationError, match="Missing required 'customers'"):
        _resolve_job_inputs(
            engine, _make_job("all"), storage, tmp_path  # type: ignore[arg-type]
        )


def test_all_scope_products_optional_but_rejects_unmapped_products(tmp_path: Path) -> None:
    engine_no_prod = _FakeEngine(
        [
            _make_dataset_row(2, "customers", "mapped"),
            _make_dataset_row(3, "orders", "mapped"),
        ]
    )
    storage = _FakeStorage()
    p_path, _, c_path, _, o_path, _ = _resolve_job_inputs(
        engine_no_prod, _make_job("all"), storage, tmp_path  # type: ignore[arg-type]
    )
    assert p_path is None
    assert c_path is not None and o_path is not None

    engine_unmapped_prod = _FakeEngine(
        [
            _make_dataset_row(1, "products", "uploaded"),
            _make_dataset_row(2, "customers", "mapped"),
            _make_dataset_row(3, "orders", "mapped"),
        ]
    )
    with pytest.raises(JobValidationError, match="Uploaded 'products' dataset is not mapped"):
        _resolve_job_inputs(
            engine_unmapped_prod, _make_job("all"), storage, tmp_path  # type: ignore[arg-type]
        )


def test_unsupported_scope_fails_safely(tmp_path: Path) -> None:
    engine = _FakeEngine([_make_dataset_row(1, "products", "mapped")])
    storage = _FakeStorage()

    with pytest.raises(JobValidationError, match="Unsupported dataset_scope"):
        _resolve_job_inputs(
            engine, _make_job("invalid_scope"), storage, tmp_path  # type: ignore[arg-type]
        )


def test_missing_storage_object_raises_job_validation_error(tmp_path: Path) -> None:
    engine = _FakeEngine([_make_dataset_row(1, "products", "mapped")])
    storage = _FakeStorage(missing_keys={"ws/2/proj/2/products_1.csv"})

    with pytest.raises(JobValidationError, match="Products CSV file is missing from storage"):
        _resolve_job_inputs(
            engine, _make_job("products"), storage, tmp_path  # type: ignore[arg-type]
        )


def test_resolve_job_inputs_enforces_workspace_and_project_isolation(tmp_path: Path) -> None:
    captured_sql: list[str] = []

    class _FilteringFakeEngine:
        def __init__(self, rows: list[SimpleNamespace]) -> None:
            self._rows = rows

        def connect(self):
            rows = self._rows

            class _Conn:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def execute(self, stmt):
                    compiled = str(stmt.compile(compile_kwargs={"literal_binds": True}))
                    captured_sql.append(compiled)
                    filtered = [
                        r
                        for r in rows
                        if f"workspace_id = {r.workspace_id}" in compiled
                        and f"project_id = {r.project_id}" in compiled
                    ]
                    return SimpleNamespace(all=lambda: filtered)

            return _Conn()

    engine = _FilteringFakeEngine(
        [
            _make_dataset_row(99, "products", "mapped", workspace_id=2, project_id=99),
            _make_dataset_row(98, "products", "mapped", workspace_id=9, project_id=2),
            _make_dataset_row(1, "products", "mapped", workspace_id=2, project_id=2),
        ]
    )
    storage = _FakeStorage()

    p_path, _, c_path, _, o_path, _ = _resolve_job_inputs(
        engine, _make_job("products", workspace_id=2, project_id=2), storage, tmp_path  # type: ignore[arg-type]
    )

    assert p_path == tmp_path / "products.csv"
    assert c_path is None and o_path is None
    assert storage.downloaded_keys == ["ws/2/proj/2/products_1.csv"]
    assert len(captured_sql) == 1
    assert "workspace_id = 2" in captured_sql[0]
    assert "project_id = 2" in captured_sql[0]
