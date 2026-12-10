"""Tests for STR-02 Phase 3: Quarantine, Recovery, Purge, Crash Recovery, and CLI."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from backend.app.storage.base import (
    S3StorageBackend,
    StorageError,
    TransientStorageError,
)
from backend.app.storage.coordination import CleanupAdvisoryLock, CleanupLockError
from backend.app.storage.discovery import DiscoveryDatabaseError
from backend.app.storage.lifecycle import (
    QUARANTINE_MANIFEST_VERSION,
    QuarantineManifest,
    StorageLifecycleService,
    build_manifest_key,
    build_quarantine_dest_key,
)
from backend.app.storage.local import LocalStorageBackend
from backend.app.storage.retention import RetentionPolicy
from src.db.connection import get_engine
from src.main import main as cli_main
from tests.test_lifecycle_discovery import _cleanup_test_db, _seed_test_db
from tests.test_storage_lifecycle import _LifecycleFakeS3Client


def _make_storage(kind: str, tmp_path: Path):
    if kind == "local":
        return LocalStorageBackend(tmp_path / "uploads")
    return S3StorageBackend(
        bucket_name="b",
        region="us-east-1",
        client=_LifecycleFakeS3Client(),
    )


def _age_orphan(storage, key: str, when: datetime) -> None:
    if isinstance(storage, LocalStorageBackend):
        ts = when.timestamp()
        os.utime(storage.root_dir / key, (ts, ts))
    else:
        storage._client.objects[("b", key)]["LastModified"] = when


# ---------------------------------------------------------------------------
# 1. Quarantine, Recovery, and Purge Happy Paths + Protection (Local & S3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_kind", ["local", "s3"])
def test_quarantine_recover_and_purge_lifecycle(
    backend_kind: str,
    tmp_path: Path,
) -> None:
    engine = get_engine(use_test_db=True)
    _seed_test_db(engine)
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    old_time = now - timedelta(days=3)

    try:
        storage = _make_storage(backend_kind, tmp_path)
        orphan_key = "workspaces/901/projects/9001/quarantine/tx2_fail/orders_rejected.csv"
        active_key = "workspaces/901/projects/9002/datasets/queued.csv"
        unknown_key = "unmanaged/stray.csv"
        other_ws_key = "workspaces/902/projects/9006/quarantine/tx2_fail/orders_rejected.csv"

        storage.put_bytes(orphan_key, b"row1,bad\n")
        storage.put_bytes(active_key, b"queued-data")
        storage.put_bytes(unknown_key, b"unknown-data")
        storage.put_bytes(other_ws_key, b"other-ws-data")
        _age_orphan(storage, orphan_key, old_time)
        _age_orphan(storage, other_ws_key, old_time)

        service = StorageLifecycleService(
            storage=storage,
            engine=engine,
            temp_dir=tmp_path / "empty_tmp",
        )

        # Dry-run mutates nothing
        dry = service.quarantine(workspace_id=901, dry_run=True, now=now)
        assert storage.exists(orphan_key) is True
        assert storage.exists(build_quarantine_dest_key(orphan_key)) is False
        assert dry.succeeded_count >= 1

        # Execute quarantine scoped to workspace 901
        q_report = service.quarantine(workspace_id=901, dry_run=False, now=now)
        by_key = {i.storage_key: i for i in q_report.items}
        assert by_key[orphan_key].status == "QUARANTINED"
        assert by_key[active_key].status == "SKIPPED"
        assert storage.exists(orphan_key) is False
        assert storage.exists(active_key) is True
        assert storage.exists(unknown_key) is True
        assert storage.exists(other_ws_key) is True  # workspace isolation

        q_key = build_quarantine_dest_key(orphan_key)
        m_key = build_manifest_key(q_key)
        assert storage.exists(q_key) is True
        assert storage.exists(m_key) is True
        manifest = QuarantineManifest.from_json_bytes(
            storage.get_bytes(m_key),
            expected_quarantine_key=q_key,
        )
        assert manifest.manifest_version == QUARANTINE_MANIFEST_VERSION
        assert manifest.workspace_id == 901
        assert manifest.project_id == 9001
        assert manifest.size_bytes == len(b"row1,bad\n")
        assert b"row1,bad" not in storage.get_bytes(m_key)  # no file contents in manifest

        # Repeated quarantine execution is idempotent
        q_again = service.quarantine(workspace_id=901, dry_run=False, now=now)
        assert q_again.failed_count == 0

        # Purge before 7-day recovery window must skip
        p_early = service.purge(
            workspace_id=901,
            dry_run=False,
            now=now + timedelta(days=6),
        )
        assert p_early.items[0].status == "SKIPPED"
        assert storage.exists(q_key) is True

        # Recover back to original_key
        rec_report = service.recover(
            workspace_id=901,
            original_key=orphan_key,
            dry_run=False,
        )
        assert rec_report.succeeded_count == 1
        assert rec_report.items[0].status == "RECOVERED"
        assert storage.get_bytes(orphan_key) == b"row1,bad\n"
        assert storage.exists(q_key) is False
        assert storage.exists(m_key) is False

        # Re-quarantine and purge after 7-day recovery window
        _age_orphan(storage, orphan_key, old_time)
        service.quarantine(workspace_id=901, dry_run=False, now=now)
        p_ready = service.purge(
            workspace_id=901,
            dry_run=False,
            now=now + timedelta(days=8),
        )
        assert p_ready.succeeded_count == 1
        assert p_ready.items[0].status == "PURGED"
        assert storage.exists(q_key) is False
        assert storage.exists(m_key) is False

        # Repeated purge is idempotent
        p_repeat = service.purge(
            workspace_id=901,
            dry_run=False,
            now=now + timedelta(days=8),
        )
        assert p_repeat.succeeded_count == 0
        assert p_repeat.failed_count == 0
    finally:
        _cleanup_test_db(engine)


# ---------------------------------------------------------------------------
# 2. Quarantine Failure & Conflict Scenarios
# ---------------------------------------------------------------------------


def test_quarantine_conflict_copy_size_and_manifest_failures_preserve_original(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = get_engine(use_test_db=True)
    _seed_test_db(engine)
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    old_time = now - timedelta(days=3)

    try:
        storage = LocalStorageBackend(tmp_path / "uploads")
        orphan_key = "workspaces/901/projects/9001/quarantine/tx2_fail/orders_rejected.csv"
        q_key = build_quarantine_dest_key(orphan_key)
        storage.put_bytes(orphan_key, b"keep-me")
        _age_orphan(storage, orphan_key, old_time)
        service = StorageLifecycleService(
            storage=storage,
            engine=engine,
            temp_dir=tmp_path / "empty_tmp",
        )

        # A. Unrelated destination conflict preserves both
        storage.put_bytes(q_key, b"unrelated-existing")
        res_conflict = service.quarantine(workspace_id=901, dry_run=False, now=now)
        assert res_conflict.failed_count == 1
        assert storage.get_bytes(orphan_key) == b"keep-me"
        assert storage.get_bytes(q_key) == b"unrelated-existing"
        storage.delete(q_key)

        # B. Copy failure preserves original
        monkeypatch.setattr(
            storage,
            "copy_object",
            MagicMock(side_effect=TransientStorageError("copy failed")),
        )
        res_copy_err = service.quarantine(workspace_id=901, dry_run=False, now=now)
        assert res_copy_err.failed_count == 1
        assert storage.get_bytes(orphan_key) == b"keep-me"
        monkeypatch.undo()

        # C. Manifest write failure preserves original
        orig_put = storage.put_bytes

        def _fail_manifest(key: str, data: bytes):
            if key.endswith(".lifecycle.json"):
                raise StorageError("manifest write failed")
            return orig_put(key, data)

        monkeypatch.setattr(storage, "put_bytes", _fail_manifest)
        res_manifest_err = service.quarantine(workspace_id=901, dry_run=False, now=now)
        assert res_manifest_err.failed_count == 1
        assert storage.get_bytes(orphan_key) == b"keep-me"
        monkeypatch.undo()
    finally:
        _cleanup_test_db(engine)


# ---------------------------------------------------------------------------
# 3. Crash-Recovery Transitions (Never Lose Only Valid Copy)
# ---------------------------------------------------------------------------


def test_quarantine_crash_recovery_at_every_stage(tmp_path: Path) -> None:
    engine = get_engine(use_test_db=True)
    _seed_test_db(engine)
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    old_time = now - timedelta(days=3)

    try:
        storage = LocalStorageBackend(tmp_path / "uploads")
        orphan_key = "workspaces/901/projects/9001/quarantine/crash/orders_rejected.csv"
        q_key = build_quarantine_dest_key(orphan_key)
        m_key = build_manifest_key(q_key)
        storage.put_bytes(orphan_key, b"precious-data")
        _age_orphan(storage, orphan_key, old_time)
        service = StorageLifecycleService(
            storage=storage,
            engine=engine,
            temp_dir=tmp_path / "empty_tmp",
        )

        # Case 1: Crash after copy succeeded, before manifest created
        storage.copy_object(orphan_key, q_key, overwrite=False)
        res1 = service.quarantine(workspace_id=901, dry_run=False, now=now)
        assert res1.failed_count == 0
        assert storage.exists(orphan_key) is False
        assert storage.get_bytes(q_key) == b"precious-data"
        assert storage.exists(m_key) is True

        # Case 2: Interrupted recovery (original restored, quarantine/manifest still present)
        storage.copy_object(q_key, orphan_key, overwrite=False)
        res_rec = service.recover(workspace_id=901, original_key=orphan_key, dry_run=False)
        assert res_rec.succeeded_count == 1
        assert storage.get_bytes(orphan_key) == b"precious-data"
        assert storage.exists(q_key) is False
        assert storage.exists(m_key) is False

        # Case 3: Crash after manifest created, before original deleted
        _age_orphan(storage, orphan_key, old_time)
        storage.copy_object(orphan_key, q_key, overwrite=False)
        manifest = QuarantineManifest(
            manifest_version=1,
            original_key=orphan_key,
            quarantine_key=q_key,
            workspace_id=901,
            project_id=9001,
            classification="ORPHAN_UNREFERENCED",
            size_bytes=len(b"precious-data"),
            sha256=__import__("hashlib").sha256(b"precious-data").hexdigest(),
            original_last_modified=old_time.isoformat(),
            quarantined_at=now.isoformat(),
            eligible_for_purge_at=(now + timedelta(days=7)).isoformat(),
            cleanup_execution_id="prev-exec",
            reason="resumed",
        )
        storage.put_bytes(m_key, manifest.to_json_bytes())
        res2 = service.quarantine(workspace_id=901, dry_run=False, now=now)
        assert res2.failed_count == 0
        assert storage.exists(orphan_key) is False
        assert storage.get_bytes(q_key) == b"precious-data"
    finally:
        _cleanup_test_db(engine)


# ---------------------------------------------------------------------------
# 4. Recovery & Purge Safety Checks + Lock/DB Outage
# ---------------------------------------------------------------------------


def test_recovery_and_purge_safety_guards(tmp_path: Path) -> None:
    engine = get_engine(use_test_db=True)
    _seed_test_db(engine)
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    old_time = now - timedelta(days=10)

    try:
        storage = LocalStorageBackend(tmp_path / "uploads")
        orig = "workspaces/901/projects/9001/quarantine/bad/orders_rejected.csv"
        q_key = build_quarantine_dest_key(orig)
        m_key = build_manifest_key(q_key)
        storage.put_bytes(q_key, b"quarantined-bytes")
        storage.put_bytes(m_key, b"{not-valid-json")

        service = StorageLifecycleService(
            storage=storage,
            engine=engine,
            policy=RetentionPolicy(quarantine_recovery_days=7),
            temp_dir=tmp_path / "empty_tmp",
        )

        # Invalid manifest -> recover fails, purge skips, nothing deleted
        rec_bad = service.recover(workspace_id=901, dry_run=False)
        assert rec_bad.failed_count == 1
        purge_bad = service.purge(workspace_id=901, dry_run=False, now=old_time + timedelta(days=30))
        assert purge_bad.skipped_count == 1
        assert storage.exists(q_key) is True

        # Missing quarantine object for explicit --key
        rec_missing = service.recover(
            workspace_id=901,
            original_key="workspaces/901/projects/9001/datasets/nope.csv",
            dry_run=False,
        )
        assert rec_missing.failed_count == 1

        # Valid manifest, but destination conflict refuses overwrite
        manifest = QuarantineManifest(
            manifest_version=1,
            original_key=orig,
            quarantine_key=q_key,
            workspace_id=901,
            project_id=9001,
            classification="ORPHAN_UNREFERENCED",
            size_bytes=len(b"quarantined-bytes"),
            sha256=__import__("hashlib").sha256(b"quarantined-bytes").hexdigest(),
            original_last_modified=old_time.isoformat(),
            quarantined_at=old_time.isoformat(),
            eligible_for_purge_at=(old_time + timedelta(days=7)).isoformat(),
            cleanup_execution_id="exec-1",
            reason="test",
        )
        storage.put_bytes(m_key, manifest.to_json_bytes())
        storage.put_bytes(orig, b"different-existing-file")
        rec_conflict = service.recover(workspace_id=901, original_key=orig, dry_run=False)
        assert rec_conflict.failed_count == 1
        assert storage.get_bytes(orig) == b"different-existing-file"
        assert storage.get_bytes(q_key) == b"quarantined-bytes"

        # Active project protects quarantined artifact from purge
        active_orig = "workspaces/901/projects/9002/datasets/queued.csv"
        active_q = build_quarantine_dest_key(active_orig)
        active_m = build_manifest_key(active_q)
        storage.put_bytes(active_q, b"active-q")
        storage.put_bytes(
            active_m,
            QuarantineManifest(
                manifest_version=1,
                original_key=active_orig,
                quarantine_key=active_q,
                workspace_id=901,
                project_id=9002,
                classification="ORPHAN_UNREFERENCED",
                size_bytes=len(b"active-q"),
                sha256=__import__("hashlib").sha256(b"active-q").hexdigest(),
                original_last_modified=old_time.isoformat(),
                quarantined_at=old_time.isoformat(),
                eligible_for_purge_at=(old_time + timedelta(days=7)).isoformat(),
                cleanup_execution_id="exec-2",
                reason="test",
            ).to_json_bytes(),
        )
        storage.delete(q_key)
        storage.delete(m_key)
        purge_active = service.purge(workspace_id=901, dry_run=False, now=now)
        assert purge_active.skipped_count == 1
        assert storage.exists(active_q) is True

        # Advisory lock contention blocks quarantine/recover/purge
        with CleanupAdvisoryLock(engine):
            with pytest.raises(CleanupLockError):
                service.quarantine(workspace_id=901, dry_run=False, now=now)
            with pytest.raises(CleanupLockError):
                service.recover(workspace_id=901, dry_run=False)
            with pytest.raises(CleanupLockError):
                service.purge(workspace_id=901, dry_run=False, now=now)

        # DB unavailable fails closed
        bad_engine = MagicMock()
        bad_engine.connect.side_effect = OperationalError("SELECT 1", {}, Exception("db down"))
        bad_svc = StorageLifecycleService(storage=storage, engine=bad_engine, temp_dir=tmp_path)
        with pytest.raises(CleanupLockError):
            bad_svc.purge(dry_run=False, now=now)
    finally:
        _cleanup_test_db(engine)


# ---------------------------------------------------------------------------
# 5. CLI End-to-End Integration (Temporary Local Storage + pipecraft_test)
# ---------------------------------------------------------------------------


def test_cli_cleanup_execute_recover_and_purge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    engine = get_engine(use_test_db=True)
    _seed_test_db(engine)
    storage = LocalStorageBackend(tmp_path / "uploads")
    orphan_key = "workspaces/901/projects/9001/quarantine/cli/orders_rejected.csv"
    storage.put_bytes(orphan_key, b"cli-data")
    old_ts = (datetime.now(timezone.utc) - timedelta(days=3)).timestamp()
    os.utime(storage.root_dir / orphan_key, (old_ts, old_ts))

    monkeypatch.setattr("src.main._build_cleanup_storage", lambda: storage)
    monkeypatch.setattr("src.main.get_engine", lambda **_kwargs: engine)

    try:
        assert cli_main(["cleanup", "--execute", "--workspace-id", "901"]) == 0
        q_key = build_quarantine_dest_key(orphan_key)
        assert storage.exists(orphan_key) is False
        assert storage.exists(q_key) is True

        assert cli_main(["cleanup", "--recover", "--dry-run", "--workspace-id", "901"]) == 0
        assert cli_main(["cleanup", "--recover", "--execute", "--workspace-id", "901"]) == 0
        assert storage.get_bytes(orphan_key) == b"cli-data"
        assert storage.exists(q_key) is False

        assert cli_main(["cleanup", "--purge", "--dry-run", "--workspace-id", "901"]) == 0
        assert cli_main(["cleanup", "--purge", "--execute", "--workspace-id", "901"]) == 0
    finally:
        _cleanup_test_db(engine)
