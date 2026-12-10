"""Tests for STR-02 Phase 2 candidate discovery, retention, and advisory locking."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from backend.app.storage.base import (
    S3StorageBackend,
    StoredObjectSummary,
    TransientStorageError,
)
from backend.app.storage.coordination import CleanupAdvisoryLock, CleanupLockError
from backend.app.storage.discovery import (
    DiscoveryDatabaseError,
    LifecycleDiscoveryService,
)
from backend.app.storage.local import LocalStorageBackend
from backend.app.storage.retention import (
    LifecycleClassification,
    RetentionPolicy,
    evaluate_retention,
)
from src.db.connection import get_engine
from src.main import build_parser, main as cli_main
from tests.test_storage_lifecycle import _LifecycleFakeS3Client


def _seed_test_db(engine) -> None:
    """Seed isolated test records in pipecraft_test for discovery tests."""
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO platform.workspaces (workspace_id, name)
                VALUES (901, 'WS 901'), (902, 'WS 902')
                ON CONFLICT (workspace_id) DO NOTHING
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO platform.projects (project_id, workspace_id, name, deleted_at)
                VALUES
                    (9001, 901, 'Active Proj', NULL),
                    (9002, 901, 'Queued Proj', NULL),
                    (9003, 901, 'Locked Proj', NULL),
                    (9004, 901, 'Retry Proj', NULL),
                    (9005, 901, 'Deleted Proj', :deleted_at),
                    (9006, 902, 'Other WS Proj', NULL)
                ON CONFLICT (project_id) DO UPDATE
                SET deleted_at = EXCLUDED.deleted_at
                """
            ),
            {"deleted_at": now - timedelta(days=100)},
        )
        conn.execute(
            text(
                """
                INSERT INTO metadata.etl_pipeline_runs (run_id, workspace_id, project_id, pipeline_name, run_code, run_mode, started_at, finished_at, status)
                VALUES
                    (9901, 901, 9001, 'pipecraft_etl', 'run_ok', 'incremental', :t_old, :t_old, 'completed'),
                    (9902, 901, 9001, 'pipecraft_etl', 'run_fail', 'incremental', :t_fail, :t_fail, 'failed'),
                    (9903, 901, 9004, 'pipecraft_etl', 'run_retry', 'incremental', :t_fail, :t_fail, 'failed')
                ON CONFLICT (run_id) DO NOTHING
                """
            ),
            {
                "t_old": now - timedelta(days=95),
                "t_fail": now - timedelta(days=20),
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO platform.etl_jobs (
                    job_id, workspace_id, project_id, run_id, execution_mode,
                    status, current_stage, attempt_count, max_attempts, finished_at
                )
                VALUES
                    (9801, 901, 9001, 9901, 'incremental', 'completed', 'completed', 1, 3, :t_temp_old),
                    (9802, 901, 9002, NULL, 'incremental', 'queued', 'queued', 0, 3, NULL),
                    (9803, 901, 9004, 9903, 'incremental', 'failed', 'transforming', 1, 3, NULL)
                ON CONFLICT (job_id) DO NOTHING
                """
            ),
            {"t_temp_old": now - timedelta(hours=12)},
        )
        conn.execute(
            text(
                """
                INSERT INTO platform.project_execution_locks (
                    project_id, workspace_id, owner_type, owner_token,
                    fencing_token, acquired_at, heartbeat_at, expires_at
                )
                VALUES (9003, 901, 'worker', 'tok-9003', 1, :now, :now, :exp)
                ON CONFLICT (project_id) DO UPDATE SET expires_at = EXCLUDED.expires_at
                """
            ),
            {"now": now, "exp": now + timedelta(minutes=10)},
        )
        conn.execute(
            text(
                """
                INSERT INTO platform.pending_uploads (
                    upload_token, workspace_id, project_id, dataset_type,
                    original_filename, storage_key, declared_size_bytes,
                    uploaded_size_bytes, expires_at
                )
                VALUES
                    ('tok-exp-901', 901, 9001, 'orders', 'o.csv', 'workspaces/901/projects/9001/datasets/exp_upload.csv', 10, NULL, :exp_old),
                    ('tok-res-901', 901, 9001, 'orders', 'o.csv', 'workspaces/901/projects/9001/datasets/res_upload.csv', 10, -1, :exp_recent),
                    ('tok-act-901', 901, 9001, 'orders', 'o.csv', 'workspaces/901/projects/9001/datasets/act_upload.csv', 10, NULL, :exp_future)
                ON CONFLICT (upload_token) DO NOTHING
                """
            ),
            {
                "exp_old": now - timedelta(hours=2),
                "exp_recent": now - timedelta(hours=2),
                "exp_future": now + timedelta(hours=2),
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO platform.datasets (
                    dataset_id, workspace_id, project_id, dataset_type,
                    original_filename, storage_key, file_size_bytes, row_count,
                    status, detected_columns_json, duplicate_columns_json,
                    sample_records_json, suggested_mapping_json, column_mapping_json, created_at
                )
                VALUES
                    (9701, 901, 9001, 'orders', 'old.csv', 'workspaces/901/projects/9001/datasets/superseded.csv', 10, 1, 'mapped', '[]', '[]', '[]', '{}', '{}', :t_old),
                    (9702, 901, 9001, 'orders', 'new.csv', 'workspaces/901/projects/9001/datasets/latest.csv', 10, 1, 'mapped', '[]', '[]', '[]', '{}', '{}', :now),
                    (9703, 901, 9005, 'orders', 'del.csv', 'workspaces/901/projects/9005/datasets/deleted_proj.csv', 10, 1, 'mapped', '[]', '[]', '[]', '{}', '{}', :t_old)
                ON CONFLICT (dataset_id) DO NOTHING
                """
            ),
            {"t_old": now - timedelta(days=95), "now": now},
        )
        conn.execute(
            text(
                """
                INSERT INTO platform.etl_run_source_quality (
                    quality_id, workspace_id, project_id, run_id, job_id,
                    source_name, input_count, valid_count, rejected_count,
                    rejection_summary_json, quarantine_storage_key
                )
                VALUES
                    (9601, 901, 9001, 9901, 9801, 'orders', 10, 9, 1, '{}', 'workspaces/901/projects/9001/quarantine/run_ok/orders_rejected.csv'),
                    (9602, 901, 9001, 9902, NULL, 'orders', 10, 0, 10, '{}', 'workspaces/901/projects/9001/quarantine/run_fail/orders_rejected.csv')
                ON CONFLICT (quality_id) DO NOTHING
                """
            )
        )


def _cleanup_test_db(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM platform.etl_run_source_quality WHERE quality_id IN (9601, 9602)"))
        conn.execute(text("DELETE FROM platform.datasets WHERE dataset_id IN (9701, 9702, 9703)"))
        conn.execute(text("DELETE FROM platform.pending_uploads WHERE upload_token IN ('tok-exp-901', 'tok-res-901', 'tok-act-901')"))
        conn.execute(text("DELETE FROM platform.project_execution_locks WHERE project_id = 9003"))
        conn.execute(text("DELETE FROM platform.etl_jobs WHERE job_id IN (9801, 9802, 9803)"))
        conn.execute(text("DELETE FROM metadata.etl_pipeline_runs WHERE run_id IN (9901, 9902, 9903)"))
        conn.execute(text("DELETE FROM platform.projects WHERE project_id IN (9001, 9002, 9003, 9004, 9005, 9006)"))
        conn.execute(text("DELETE FROM platform.workspaces WHERE workspace_id IN (901, 902)"))


# ---------------------------------------------------------------------------
# 1. Retention Policy & Timestamp Tests
# ---------------------------------------------------------------------------


def test_retention_policy_validation_and_deterministic_decisions() -> None:
    with pytest.raises(ValueError):
        RetentionPolicy(incomplete_upload_grace_hours=0)
    with pytest.raises(ValueError):
        RetentionPolicy(quarantine_recovery_days=-1)

    policy = RetentionPolicy()
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)

    # Unknown ownership is never eligible
    d_unknown = evaluate_retention(
        LifecycleClassification.UNKNOWN_OWNERSHIP,
        reference_time=now - timedelta(days=365),
        now=now,
        policy=policy,
        is_protected=False,
    )
    assert d_unknown.eligible is False

    # Protected artifact is never eligible
    d_prot = evaluate_retention(
        LifecycleClassification.COMPLETED_ARTIFACT,
        reference_time=now - timedelta(days=365),
        now=now,
        policy=policy,
        is_protected=True,
    )
    assert d_prot.eligible is False

    # Missing timestamp never fabricates age
    d_missing = evaluate_retention(
        LifecycleClassification.ORPHAN_UNREFERENCED,
        reference_time=None,
        now=now,
        policy=policy,
        is_protected=False,
    )
    assert d_missing.eligible is False
    assert d_missing.eligible_at is None

    # Non-UTC timezone normalized accurately
    ist = timezone(timedelta(hours=5, minutes=30))
    ref_ist = datetime(2026, 12, 9, 17, 29, 0, tzinfo=ist)  # 11:59 UTC (24h01m ago)
    d_orphan = evaluate_retention(
        LifecycleClassification.ORPHAN_UNREFERENCED,
        reference_time=ref_ist,
        now=now,
        policy=policy,
        is_protected=False,
    )
    assert d_orphan.eligible is True
    assert d_orphan.eligible_at is not None and d_orphan.eligible_at.tzinfo == timezone.utc


# ---------------------------------------------------------------------------
# 2. Full End-to-End Discovery against pipecraft_test (Local & Mocked S3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_kind", ["local", "s3"])
def test_discovery_classifications_protection_isolation_and_no_mutations(
    backend_kind: str,
    tmp_path: Path,
) -> None:
    engine = get_engine(use_test_db=True)
    _seed_test_db(engine)
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    old_epoch = (now - timedelta(days=3)).timestamp()

    try:
        if backend_kind == "local":
            storage = LocalStorageBackend(tmp_path / "uploads")
        else:
            storage = S3StorageBackend(
                bucket_name="b",
                region="us-east-1",
                client=_LifecycleFakeS3Client(),
            )

        keys = [
            "workspaces/901/projects/9001/datasets/exp_upload.csv",
            "workspaces/901/projects/9001/datasets/res_upload.csv",
            "workspaces/901/projects/9001/datasets/act_upload.csv",
            "workspaces/901/projects/9001/datasets/superseded.csv",
            "workspaces/901/projects/9001/datasets/latest.csv",
            "workspaces/901/projects/9005/datasets/deleted_proj.csv",
            "workspaces/901/projects/9001/quarantine/run_ok/orders_rejected.csv",
            "workspaces/901/projects/9001/quarantine/run_fail/orders_rejected.csv",
            "workspaces/901/projects/9001/quarantine/failed_tx2/orders_rejected.csv",  # unreferenced
            "workspaces/901/projects/999999/datasets/missing_proj.csv",  # missing project -> UNKNOWN
            "workspaces/901/projects/9002/datasets/queued.csv",  # active job
            "workspaces/901/projects/9003/datasets/locked.csv",  # active lock
            "workspaces/901/projects/9004/datasets/retry.csv",  # retryable job
            "workspaces/902/projects/9006/datasets/other_ws.csv",  # workspace isolation
            "unmanaged/random.csv",  # unknown ownership
            "lifecycle-quarantine/workspaces/901/projects/9001/datasets/q1.csv",
        ]
        for k in keys:
            storage.put_bytes(k, b"data")
        storage.put_bytes(
            "lifecycle-quarantine/workspaces/901/projects/9001/datasets/q1.csv.lifecycle.json",
            json.dumps(
                {
                    "workspace_id": 901,
                    "project_id": 9001,
                    "quarantined_at": (now - timedelta(days=10)).isoformat(),
                }
            ).encode("utf-8"),
        )
        if isinstance(storage, LocalStorageBackend):
            orphan_path = storage.root_dir / "workspaces/901/projects/9001/quarantine/failed_tx2/orders_rejected.csv"
            os.utime(orphan_path, (old_epoch, old_epoch))
        else:
            # Make S3 LastModified old enough for unreferenced 24h grace
            fake_client = storage._client
            fake_client.objects[("b", "workspaces/901/projects/9001/quarantine/failed_tx2/orders_rejected.csv")][
                "LastModified"
            ] = now - timedelta(days=3)

        # Create temp directories
        temp_root = tmp_path / "tmp_dirs"
        temp_root.mkdir()
        (temp_root / "pipecraft_job_9801_old").mkdir()
        (temp_root / "pipecraft_job_9802_active").mkdir()
        (temp_root / "pipecraft_job_777777_missing").mkdir()

        service = LifecycleDiscoveryService(
            storage=storage,
            engine=engine,
            temp_dir=temp_root,
        )

        # Workspace-scoped discovery (WS 901 only)
        report = service.discover(
            workspace_id=901,
            page_size=2,
            batch_size=3,
            include_quarantined=True,
            now=now,
        )
        by_key = {c.storage_key: c for c in report.candidates}

        assert "workspaces/902/projects/9006/datasets/other_ws.csv" not in by_key
        assert "unmanaged/random.csv" not in by_key
        assert "temp://pipecraft_job_777777_missing" not in by_key

        assert by_key["workspaces/901/projects/9001/datasets/exp_upload.csv"].classification == LifecycleClassification.ABANDONED_UPLOAD
        assert by_key["workspaces/901/projects/9001/datasets/exp_upload.csv"].eligible_for_action is True
        assert by_key["workspaces/901/projects/9001/datasets/res_upload.csv"].classification == LifecycleClassification.ABANDONED_UPLOAD
        assert by_key["workspaces/901/projects/9001/datasets/res_upload.csv"].eligible_for_action is False  # 24h grace for -1
        assert by_key["workspaces/901/projects/9001/datasets/act_upload.csv"].classification == LifecycleClassification.ACTIVE_REFERENCED
        assert by_key["workspaces/901/projects/9001/datasets/act_upload.csv"].protected is True
        assert by_key["workspaces/901/projects/9001/datasets/superseded.csv"].classification == LifecycleClassification.COMPLETED_ARTIFACT
        assert by_key["workspaces/901/projects/9001/datasets/superseded.csv"].eligible_for_action is True
        assert by_key["workspaces/901/projects/9001/datasets/latest.csv"].classification == LifecycleClassification.ACTIVE_REFERENCED
        assert by_key["workspaces/901/projects/9001/datasets/latest.csv"].protected is True
        assert by_key["workspaces/901/projects/9005/datasets/deleted_proj.csv"].classification == LifecycleClassification.DELETED_PROJECT_OR_RUN_ARTIFACT
        assert by_key["workspaces/901/projects/9005/datasets/deleted_proj.csv"].eligible_for_action is True
        assert by_key["workspaces/901/projects/9001/quarantine/run_fail/orders_rejected.csv"].classification == LifecycleClassification.FAILED_JOB_ARTIFACT
        assert by_key["workspaces/901/projects/9001/quarantine/run_fail/orders_rejected.csv"].eligible_for_action is True
        assert by_key["workspaces/901/projects/9001/quarantine/failed_tx2/orders_rejected.csv"].classification == LifecycleClassification.ORPHAN_UNREFERENCED
        assert by_key["workspaces/901/projects/9001/quarantine/failed_tx2/orders_rejected.csv"].eligible_for_action is True
        assert by_key["workspaces/901/projects/999999/datasets/missing_proj.csv"].classification == LifecycleClassification.UNKNOWN_OWNERSHIP
        assert by_key["workspaces/901/projects/999999/datasets/missing_proj.csv"].protected is True
        assert by_key["workspaces/901/projects/999999/datasets/missing_proj.csv"].eligible_for_action is False
        assert by_key["workspaces/901/projects/9002/datasets/queued.csv"].classification == LifecycleClassification.PROTECTED_ACTIVE_JOB
        assert by_key["workspaces/901/projects/9003/datasets/locked.csv"].classification == LifecycleClassification.PROTECTED_ACTIVE_JOB
        assert by_key["workspaces/901/projects/9004/datasets/retry.csv"].classification == LifecycleClassification.PROTECTED_RETRYABLE_JOB
        assert by_key["lifecycle-quarantine/workspaces/901/projects/9001/datasets/q1.csv"].classification == LifecycleClassification.QUARANTINED_ARTIFACT
        assert by_key["lifecycle-quarantine/workspaces/901/projects/9001/datasets/q1.csv"].eligible_for_action is True
        assert by_key["temp://pipecraft_job_9801_old"].classification == LifecycleClassification.ABANDONED_TEMP_ARTIFACT
        assert by_key["temp://pipecraft_job_9801_old"].eligible_for_action is True
        assert by_key["temp://pipecraft_job_9802_active"].classification == LifecycleClassification.PROTECTED_ACTIVE_JOB

        # Unscoped discovery catches unmanaged & missing temp job as UNKNOWN_OWNERSHIP
        unscoped = service.discover(page_size=3, batch_size=3, include_quarantined=True, now=now)
        u_by_key = {c.storage_key: c for c in unscoped.candidates}
        assert u_by_key["unmanaged/random.csv"].classification == LifecycleClassification.UNKNOWN_OWNERSHIP
        assert u_by_key["unmanaged/random.csv"].eligible_for_action is False
        assert u_by_key["temp://pipecraft_job_777777_missing"].classification == LifecycleClassification.UNKNOWN_OWNERSHIP
        assert u_by_key["temp://pipecraft_job_777777_missing"].eligible_for_action is False

        # Idempotent repeated discovery & zero storage mutations
        unscoped_2 = service.discover(page_size=3, batch_size=3, include_quarantined=True, now=now)
        assert unscoped_2.counts_by_classification == unscoped.counts_by_classification
        for k in keys:
            assert storage.exists(k) is True
            assert storage.get_bytes(k) == b"data"
        assert (temp_root / "pipecraft_job_9801_old").exists()
    finally:
        _cleanup_test_db(engine)


# ---------------------------------------------------------------------------
# 3. Deduplication, Bounded Processing, & Failure Handling
# ---------------------------------------------------------------------------


def test_discovery_deduplicates_keys_and_enforces_max_candidates(tmp_path: Path) -> None:
    engine = get_engine(use_test_db=True)
    storage = MagicMock()
    storage.iter_objects.return_value = iter(
        [
            StoredObjectSummary("workspaces/1/projects/1/datasets/a.csv", 5, None),
            StoredObjectSummary("workspaces/1/projects/1/datasets/a.csv", 5, None),  # duplicate
            StoredObjectSummary("workspaces/1/projects/1/datasets/b.csv", 5, None),
            StoredObjectSummary("workspaces/1/projects/1/datasets/c.csv", 5, None),
        ]
    )
    service = LifecycleDiscoveryService(storage=storage, engine=engine, temp_dir=tmp_path)
    report = service.discover(max_candidates=2, include_temp_dirs=False)
    assert report.truncated is True
    assert len(report.candidates) == 2
    assert [c.storage_key for c in report.candidates] == [
        "workspaces/1/projects/1/datasets/a.csv",
        "workspaces/1/projects/1/datasets/b.csv",
    ]


def test_discovery_handles_storage_and_database_outages(tmp_path: Path) -> None:
    engine = get_engine(use_test_db=True)
    storage = MagicMock()
    storage.iter_objects.side_effect = TransientStorageError("S3 503")
    service = LifecycleDiscoveryService(storage=storage, engine=engine, temp_dir=tmp_path)
    with pytest.raises(TransientStorageError):
        service.discover(include_temp_dirs=False)

    bad_engine = MagicMock()
    bad_engine.connect.side_effect = OperationalError("SELECT 1", {}, Exception("db down"))
    local = LocalStorageBackend(tmp_path / "uploads")
    local.put_bytes("workspaces/1/projects/1/datasets/a.csv", b"x")
    service_db_down = LifecycleDiscoveryService(storage=local, engine=bad_engine, temp_dir=tmp_path)
    with pytest.raises(CleanupLockError):
        service_db_down.discover(acquire_advisory_lock=True, include_temp_dirs=False)
    with pytest.raises(DiscoveryDatabaseError):
        service_db_down.discover(acquire_advisory_lock=False, include_temp_dirs=False)


# ---------------------------------------------------------------------------
# 4. PostgreSQL Advisory Lock Coordination
# ---------------------------------------------------------------------------


def test_cleanup_advisory_lock_blocks_competing_runner_and_releases_on_exit() -> None:
    engine = get_engine(use_test_db=True)
    lock_name = "pipecraft_str02_test_lock"
    with CleanupAdvisoryLock(engine, lock_name=lock_name) as lock1:
        assert lock1.acquired is True
        with pytest.raises(CleanupLockError, match="already held"):
            with CleanupAdvisoryLock(engine, lock_name=lock_name):
                pass

    # Lock must be released after exiting the context manager
    with CleanupAdvisoryLock(engine, lock_name=lock_name) as lock2:
        assert lock2.acquired is True


# ---------------------------------------------------------------------------
# 5. CLI cleanup --dry-run
# ---------------------------------------------------------------------------


def test_cli_cleanup_dry_run_and_rejects_ambiguous_flags(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_parser()
    for bad_pair in (["--recover", "--purge"], ["--dry-run", "--execute"]):
        with pytest.raises(SystemExit):
            parser.parse_args(["cleanup", *bad_pair])

    local = LocalStorageBackend(tmp_path / "uploads")
    local.put_bytes("unmanaged/test.csv", b"123")
    engine = get_engine(use_test_db=True)

    monkeypatch.setattr("src.main._build_cleanup_storage", lambda: local)
    monkeypatch.setattr("src.main.get_engine", lambda **_kwargs: engine)

    exit_code = cli_main(["cleanup", "--dry-run", "--limit", "5"])
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "PipeCraft Storage Lifecycle Dry-Run" in out
    assert "UNKNOWN_OWNERSHIP" in out
    assert local.exists("unmanaged/test.csv") is True
