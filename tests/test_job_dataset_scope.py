"""Focused tests for Phase 1 dataset_scope support on ETL job API and repository."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from backend.app.repositories.platform_repo import DatasetRecord, InMemoryPlatformRepository
from backend.app.repositories.sqlalchemy_platform_repo import (
    SqlAlchemyPlatformRepository,
    _row_to_job,
    etl_jobs_table,
)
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


def test_sqlalchemy_etl_jobs_table_and_row_to_job() -> None:
    assert "dataset_scope" in etl_jobs_table.c

    now = datetime.now(timezone.utc)
    base = dict(
        job_id=10, workspace_id=2, project_id=2, run_id=None, execution_mode="full",
        status="queued", current_stage="queued", records_processed=0, records_accepted=0,
        records_rejected=0, error_message=None, attempt_count=0, max_attempts=3,
        worker_heartbeat_at=None, started_at=None, finished_at=None, created_at=now,
    )
    assert _row_to_job(SimpleNamespace(**base, dataset_scope="products")).dataset_scope == "products"
    assert _row_to_job(SimpleNamespace(**base)).dataset_scope == "all"


def test_sqlalchemy_create_job_inserts_dataset_scope() -> None:
    captured: list[dict] = []
    now = datetime.now(timezone.utc)

    class _FakeResult:
        def __init__(self, scope: str) -> None:
            self._row = SimpleNamespace(
                job_id=1, workspace_id=2, project_id=2, run_id=None, execution_mode="full",
                dataset_scope=scope, status="queued", current_stage="queued",
                records_processed=0, records_accepted=0, records_rejected=0,
                error_message=None, attempt_count=0, max_attempts=3,
                worker_heartbeat_at=None, started_at=None, finished_at=None, created_at=now,
            )

        def one(self):
            return self._row

    class _FakeConn:
        def execute(self, stmt):
            params = stmt.compile().params
            captured.append(params)
            return _FakeResult(params["dataset_scope"])

    class _FakeBegin:
        def __enter__(self):
            return _FakeConn()

        def __exit__(self, *args):
            return False

    class _FakeEngine:
        def begin(self):
            return _FakeBegin()

    repo = SqlAlchemyPlatformRepository(engine=_FakeEngine())  # type: ignore[arg-type]
    j_prod = repo.create_job(2, 2, "full", dataset_scope="products")
    j_all = repo.create_job(2, 2, "full")
    assert captured[0]["dataset_scope"] == "products"
    assert j_prod.dataset_scope == "products"
    assert captured[1]["dataset_scope"] == "all"
    assert j_all.dataset_scope == "all"


def test_verify_schema_ready_checks_migration_06() -> None:
    valid_condef = "CHECK (((dataset_scope)::text = ANY ((ARRAY['all'::character varying, 'products'::character varying, 'customers'::character varying, 'orders'::character varying])::text[])))"

    def _run_with_row(**m06_fields: object) -> list[str]:
        executed_sql: list[str] = []

        class _FakeConn:
            def execute(self, stmt):
                sql_str = str(stmt)
                executed_sql.append(sql_str)
                if "m06_is_nullable" in sql_str:
                    return SimpleNamespace(
                        one=lambda: SimpleNamespace(
                            db_ok=1,
                            has_m03=True,
                            has_m04=True,
                            has_m05=True,
                            **m06_fields,
                        )
                    )
                return None

        class _FakeBegin:
            def __enter__(self):
                return _FakeConn()

            def __exit__(self, *args):
                return False

        class _FakeEngine:
            def begin(self):
                return _FakeBegin()

        repo = SqlAlchemyPlatformRepository(engine=_FakeEngine())  # type: ignore[arg-type]
        repo.verify_schema_ready()
        return executed_sql

    # 1. Valid Migration 06 metadata
    sqls = _run_with_row(
        m06_is_nullable="NO",
        m06_default="'all'::character varying",
        m06_convalidated=True,
        m06_condef=valid_condef,
    )
    assert any("chk_etl_jobs_dataset_scope" in s for s in sqls)
    assert not any("INSERT" in s or "UPDATE" in s or "DELETE" in s or "ALTER" in s for s in sqls)

    # 2. Missing column
    with pytest.raises(RuntimeError, match="sql/ddl/06_job_dataset_scope.sql"):
        _run_with_row(
            m06_is_nullable=None,
            m06_default=None,
            m06_convalidated=None,
            m06_condef=None,
        )

    # 3. Nullable column
    with pytest.raises(RuntimeError, match="sql/ddl/06_job_dataset_scope.sql"):
        _run_with_row(
            m06_is_nullable="YES",
            m06_default="'all'::character varying",
            m06_convalidated=True,
            m06_condef=valid_condef,
        )

    # 4. Missing or incorrect default
    for bad_default in (None, "'products'::character varying"):
        with pytest.raises(RuntimeError, match="sql/ddl/06_job_dataset_scope.sql"):
            _run_with_row(
                m06_is_nullable="NO",
                m06_default=bad_default,
                m06_convalidated=True,
                m06_condef=valid_condef,
            )

    # 5. Missing constraint
    with pytest.raises(RuntimeError, match="sql/ddl/06_job_dataset_scope.sql"):
        _run_with_row(
            m06_is_nullable="NO",
            m06_default="'all'::character varying",
            m06_convalidated=None,
            m06_condef=None,
        )

    # 6. Unvalidated constraint
    with pytest.raises(RuntimeError, match="sql/ddl/06_job_dataset_scope.sql"):
        _run_with_row(
            m06_is_nullable="NO",
            m06_default="'all'::character varying",
            m06_convalidated=False,
            m06_condef=valid_condef,
        )

    # 7. Constraint permitting extra unsupported value
    with pytest.raises(RuntimeError, match="sql/ddl/06_job_dataset_scope.sql"):
        _run_with_row(
            m06_is_nullable="NO",
            m06_default="'all'::character varying",
            m06_convalidated=True,
            m06_condef="CHECK (dataset_scope IN ('all', 'products', 'customers', 'orders', 'extra'))",
        )

    # 8. Constraint missing a required value
    with pytest.raises(RuntimeError, match="sql/ddl/06_job_dataset_scope.sql"):
        _run_with_row(
            m06_is_nullable="NO",
            m06_default="'all'::character varying",
            m06_convalidated=True,
            m06_condef="CHECK (dataset_scope IN ('all', 'products', 'customers'))",
        )

    # 9. Adversarial constraint expressions (OR TRUE, permissive branch, unrecognized)
    for bad_condef in (
        "CHECK (dataset_scope IN ('all', 'products', 'customers', 'orders') OR TRUE)",
        "CHECK (((dataset_scope)::text = ANY ((ARRAY['all'::character varying, 'products'::character varying, 'customers'::character varying, 'orders'::character varying])::text[])) OR (dataset_scope = 'legacy'))",
        "CHECK (length(dataset_scope) > 0)",
    ):
        with pytest.raises(RuntimeError, match="sql/ddl/06_job_dataset_scope.sql"):
            _run_with_row(
                m06_is_nullable="NO",
                m06_default="'all'::character varying",
                m06_convalidated=True,
                m06_condef=bad_condef,
            )
