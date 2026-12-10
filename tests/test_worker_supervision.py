"""Tests for Phase 4G-4 worker DB outage resilience, fencing, and supervision."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import (
    DataError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
)

from backend.app.repositories.platform_repo import JobRecord
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository
from backend.worker.runner import (
    ETLWorker,
    WorkerConfig,
    compute_backoff_delay,
    is_transient_db_error,
    process_job,
    recover_stale_jobs,
)
from src.load.metadata_loader import (
    JobOwnershipError,
    complete_job_in_tx,
    link_job_to_run,
    start_pipeline_run,
    update_job_stage,
)
from src.services.etl_service import UncertainCommitError


def _make_config(**overrides: object) -> WorkerConfig:
    defaults: dict[str, object] = {
        "poll_interval_seconds": 0.02,
        "db_retry_initial_seconds": 0.01,
        "db_retry_max_seconds": 0.05,
        "db_retry_max_attempts": 3,
        "db_retry_jitter_ratio": 0.0,
    }
    defaults.update(overrides)
    return WorkerConfig(**defaults)  # type: ignore[arg-type]


def _make_job(
    *,
    job_id: int = 1,
    workspace_id: int = 1,
    project_id: int = 1,
    claim_token: str = "tok-1",
    claim_generation: int = 1,
) -> JobRecord:
    now = datetime.now(timezone.utc)
    return JobRecord(
        job_id=job_id,
        workspace_id=workspace_id,
        project_id=project_id,
        run_id=None,
        execution_mode="incremental",
        status="queued",
        current_stage="queued",
        records_processed=0,
        records_accepted=0,
        records_rejected=0,
        error_message=None,
        attempt_count=0,
        max_attempts=3,
        worker_heartbeat_at=now,
        started_at=None,
        finished_at=None,
        created_at=now,
        claim_token=claim_token,
        claim_generation=claim_generation,
    )


def _op_err(msg: str = "connection refused", sqlstate: str | None = None) -> OperationalError:
    orig = SimpleNamespace(sqlstate=sqlstate) if sqlstate else Exception(msg)
    return OperationalError("SELECT 1", {}, orig)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. Transient vs Permanent Exception Classification & Backoff
# ---------------------------------------------------------------------------


def test_transient_vs_permanent_db_error_classification() -> None:
    assert is_transient_db_error(_op_err("connection reset")) is True
    assert is_transient_db_error(InterfaceError("SELECT 1", {}, Exception("closed"))) is True

    # Permanent SQL/schema/data/auth errors must NOT be retried
    assert is_transient_db_error(ProgrammingError("SELECT", {}, Exception("bad col"))) is False
    assert is_transient_db_error(IntegrityError("INSERT", {}, Exception("fk"))) is False
    assert is_transient_db_error(DataError("INSERT", {}, Exception("overflow"))) is False
    assert is_transient_db_error(_op_err("auth failed", sqlstate="28P01")) is False
    assert is_transient_db_error(_op_err("undefined table", sqlstate="42P01")) is False
    assert is_transient_db_error(ValueError("bad config")) is False

    d1 = compute_backoff_delay(1, 2.0, 30.0, jitter_ratio=0.0)
    d2 = compute_backoff_delay(2, 2.0, 30.0, jitter_ratio=0.0)
    d5 = compute_backoff_delay(5, 2.0, 30.0, jitter_ratio=0.0)
    assert d1 == 2.0
    assert d2 == 4.0
    assert d5 == 30.0


# ---------------------------------------------------------------------------
# 2. DB Outage Recovery, Retry Limit, Permanent Failure & Shutdown Cancellation
# ---------------------------------------------------------------------------


def test_worker_recovers_after_transient_db_outage_and_logs_events() -> None:
    import io

    engine = MagicMock()
    worker = ETLWorker(engine=engine, config=_make_config(db_retry_max_attempts=4))
    calls = {"n": 0}

    def _run_once() -> bool:
        calls["n"] += 1
        if calls["n"] <= 2:
            raise _op_err("temporary outage")
        return False

    worker.run_once = _run_once  # type: ignore[method-assign]
    runner_logger = logging.getLogger("backend.worker.runner")
    buf = io.StringIO()
    capture_handler = logging.StreamHandler(buf)
    capture_handler.setLevel(logging.INFO)
    runner_logger.addHandler(capture_handler)
    try:
        worker.run_forever(max_iterations=1)
    finally:
        runner_logger.removeHandler(capture_handler)

    out = buf.getvalue()
    assert calls["n"] == 3
    assert engine.dispose.call_count == 2
    assert "Transient PostgreSQL outage" in out
    assert "Worker recovered from transient PostgreSQL outage" in out


def test_worker_stops_after_reaching_transient_retry_limit() -> None:
    engine = MagicMock()
    worker = ETLWorker(engine=engine, config=_make_config(db_retry_max_attempts=3))

    def _always_down() -> bool:
        raise _op_err("db down")

    worker.run_once = _always_down  # type: ignore[method-assign]
    with pytest.raises(OperationalError):
        worker.run_forever()


def test_worker_does_not_retry_permanent_database_errors() -> None:
    engine = MagicMock()
    worker = ETLWorker(engine=engine, config=_make_config(db_retry_max_attempts=5))
    calls = {"n": 0}

    def _perm_fail() -> bool:
        calls["n"] += 1
        raise ProgrammingError("SELECT bad", {}, Exception("syntax error"))

    worker.run_once = _perm_fail  # type: ignore[method-assign]
    with pytest.raises(ProgrammingError):
        worker.run_forever()
    assert calls["n"] == 1


def test_worker_retry_cancelled_promptly_by_shutdown() -> None:
    engine = MagicMock()
    worker = ETLWorker(
        engine=engine,
        config=_make_config(
            db_retry_initial_seconds=10.0,
            db_retry_max_seconds=10.0,
            db_retry_max_attempts=5,
        ),
    )

    def _down_once() -> bool:
        threading.Timer(0.05, worker.stop).start()
        raise _op_err("db down")

    worker.run_once = _down_once  # type: ignore[method-assign]
    start = time.monotonic()
    worker.run_forever()
    elapsed = time.monotonic() - start
    assert elapsed < 1.0


def test_graceful_shutdown_idle_and_during_active_job() -> None:
    engine = MagicMock()
    worker = ETLWorker(engine=engine, config=_make_config(poll_interval_seconds=0.5))
    worker.run_once = lambda: False  # type: ignore[method-assign]

    # Idle shutdown
    threading.Timer(0.05, worker.stop).start()
    worker.run_forever()

    # Shutdown during active job finishes current iteration cleanly
    worker2 = ETLWorker(engine=engine, config=_make_config())
    completed = {"done": False}

    def _active_job() -> bool:
        worker2.stop()
        time.sleep(0.05)
        completed["done"] = True
        return True

    worker2.run_once = _active_job  # type: ignore[method-assign]
    worker2.run_forever()
    assert completed["done"] is True


# ---------------------------------------------------------------------------
# 3. Claim-Token / Claim-Generation Fencing & Uncertain Commit Recovery
# ---------------------------------------------------------------------------


def test_stale_claim_token_and_generation_rejected_on_test_db(test_db_engine) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    job = repo.create_job(workspace_id=1, project_id=1, execution_mode="incremental")

    with test_db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE platform.etl_jobs "
                "SET claim_token = 'current-tok', claim_generation = 2 "
                "WHERE job_id = :job_id;"
            ),
            {"job_id": job.job_id},
        )
        run_id = start_pipeline_run(
            conn,
            pipeline_name="pipecraft_etl",
            run_mode="incremental",
            run_code="run_fence_test_01",
            workspace_id=1,
            project_id=1,
        )

    # Stale claim_token rejected
    with test_db_engine.begin() as conn:
        with pytest.raises(JobOwnershipError):
            link_job_to_run(
                conn,
                job_id=job.job_id,
                workspace_id=1,
                project_id=1,
                run_id=run_id,
                claim_token="stale-tok",
                claim_generation=2,
            )

    # Stale claim_generation rejected on stage update & completion
    with test_db_engine.begin() as conn:
        with pytest.raises(JobOwnershipError):
            update_job_stage(
                conn,
                job_id=job.job_id,
                workspace_id=1,
                project_id=1,
                stage="transforming",
                claim_token="current-tok",
                claim_generation=1,
            )
    with test_db_engine.begin() as conn:
        with pytest.raises(JobOwnershipError):
            complete_job_in_tx(
                conn,
                job_id=job.job_id,
                workspace_id=1,
                project_id=1,
                status="completed",
                records_processed=10,
                records_accepted=10,
                records_rejected=0,
                claim_token="current-tok",
                claim_generation=1,
            )


def test_db_outage_during_heartbeat_or_completion_and_uncertain_recovery(
    monkeypatch: pytest.MonkeyPatch, test_db_engine, tmp_path: Path
) -> None:
    # 1. DB outage during uncertain commit (completion) -> UncertainCommitError caught, not retried/failed
    job = _make_job(job_id=99)
    fake_inputs = (None, None, tmp_path / "c.csv", {}, tmp_path / "o.csv", {})
    monkeypatch.setattr("backend.worker.runner._resolve_job_inputs", lambda *_a: fake_inputs)
    monkeypatch.setattr(
        "backend.worker.runner.execute_etl_batch",
        MagicMock(
            side_effect=UncertainCommitError(
                run_id=123,
                workspace_id=1,
                project_id=1,
                cause=RuntimeError("conn dropped"),
            )
        ),
    )
    assert process_job(MagicMock(), job, _make_config()) is None

    # 2. DB outage during heartbeat/error-handling propagates transient OperationalError to run_forever()
    monkeypatch.setattr(
        "backend.worker.runner.execute_etl_batch",
        MagicMock(side_effect=_op_err("heartbeat lost")),
    )
    monkeypatch.setattr(
        "backend.worker.runner._read_owned_attempts",
        MagicMock(side_effect=_op_err("db unreachable")),
    )
    with pytest.raises(OperationalError):
        process_job(MagicMock(), job, _make_config())

    # 3. Recovery reconciles committed success run to completed without duplicate execution
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    db_job = repo.create_job(workspace_id=1, project_id=1, execution_mode="incremental")
    with test_db_engine.begin() as conn:
        run_id = start_pipeline_run(
            conn,
            pipeline_name="pipecraft_etl",
            run_mode="incremental",
            run_code="run_uncertain_rec_01",
            workspace_id=1,
            project_id=1,
        )
        conn.execute(
            text(
                "UPDATE metadata.etl_pipeline_runs SET status = 'success', finished_at = NOW() "
                "WHERE run_id = :run_id;"
            ),
            {"run_id": run_id},
        )
        conn.execute(
            text(
                "UPDATE platform.etl_jobs "
                "SET status = 'loading', current_stage = 'loading', run_id = :run_id, "
                "    claim_token = 'lost-tok', claim_generation = 2, "
                "    worker_heartbeat_at = NOW() - interval '600 seconds' "
                "WHERE job_id = :job_id;"
            ),
            {"job_id": db_job.job_id, "run_id": run_id},
        )

    recovered = recover_stale_jobs(test_db_engine, stale_job_seconds=360, claim_lease_seconds=30)
    assert recovered == 1
    reconciled = repo.get_job(1, 1, db_job.job_id)
    assert reconciled is not None
    assert reconciled.status == "completed"
    assert reconciled.claim_token is None
    assert reconciled.claim_generation == 3
