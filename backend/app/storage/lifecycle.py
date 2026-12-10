"""Staged storage lifecycle execution: Quarantine, Recovery, and Purge (STR-02 Phase 3)."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

import backend.app.repositories.platform_repo  # noqa: F401
from backend.app.repositories.sqlalchemy_platform_repo import (
    datasets_table,
    etl_jobs_table,
    pending_uploads_table,
    projects_table,
)
from backend.app.storage.base import (
    StorageBackend,
    StorageConflictError,
    StorageError,
    StorageObjectNotFoundError,
)
from backend.app.storage.coordination import CleanupAdvisoryLock
from backend.app.storage.discovery import (
    _ACTIVE_JOB_STATUSES,
    _LIFECYCLE_SIDECAR_SUFFIX,
    _QUARANTINE_PREFIX,
    DiscoveryDatabaseError,
    LifecycleCandidate,
    LifecycleDiscoveryService,
    parse_managed_storage_key,
    select_project_locks_stmt,
)
from backend.app.storage.retention import (
    LifecycleClassification,
    RetentionPolicy,
    normalize_utc,
)
from src.utils.logger import get_logger

logger = get_logger(__name__)

QUARANTINE_MANIFEST_VERSION = 1


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_quarantine_dest_key(original_key: str) -> str:
    """Build deterministic quarantine payload key from a validated original key."""
    clean = StorageBackend.validate_storage_key(original_key)
    if clean.startswith(_QUARANTINE_PREFIX):
        raise ValueError("Original key is already inside lifecycle-quarantine/.")
    return f"{_QUARANTINE_PREFIX}{clean}"


def build_manifest_key(quarantine_key: str) -> str:
    """Build sidecar manifest key for a quarantined payload key."""
    clean = StorageBackend.validate_storage_key(quarantine_key)
    if not clean.startswith(_QUARANTINE_PREFIX):
        raise ValueError("Manifest key must be inside lifecycle-quarantine/.")
    return f"{clean}{_LIFECYCLE_SIDECAR_SUFFIX}"


@dataclass(frozen=True)
class QuarantineManifest:
    """Auditable, secret-free sidecar manifest for a quarantined object."""

    manifest_version: int
    original_key: str
    quarantine_key: str
    workspace_id: int
    project_id: int
    classification: str
    size_bytes: int
    sha256: str
    original_last_modified: str | None
    quarantined_at: str
    eligible_for_purge_at: str
    cleanup_execution_id: str
    reason: str
    upload_token: str | None = None
    dataset_id: int | None = None
    job_id: int | None = None
    run_id: int | None = None

    def to_json_bytes(self) -> bytes:
        payload = {
            "manifest_version": self.manifest_version,
            "original_key": self.original_key,
            "quarantine_key": self.quarantine_key,
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "classification": self.classification,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "original_last_modified": self.original_last_modified,
            "quarantined_at": self.quarantined_at,
            "eligible_for_purge_at": self.eligible_for_purge_at,
            "cleanup_execution_id": self.cleanup_execution_id,
            "reason": self.reason,
            "upload_token": self.upload_token,
            "dataset_id": self.dataset_id,
            "job_id": self.job_id,
            "run_id": self.run_id,
        }
        return (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode("utf-8")

    @classmethod
    def from_json_bytes(
        cls,
        raw: bytes,
        *,
        expected_quarantine_key: str | None = None,
    ) -> "QuarantineManifest":
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Malformed quarantine manifest JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("Quarantine manifest must be a JSON object.")

        version = data.get("manifest_version")
        if version != QUARANTINE_MANIFEST_VERSION:
            raise ValueError(f"Unsupported quarantine manifest version: {version!r}")

        original_key = StorageBackend.validate_storage_key(str(data.get("original_key", "")))
        quarantine_key = StorageBackend.validate_storage_key(str(data.get("quarantine_key", "")))
        if expected_quarantine_key is not None and quarantine_key != expected_quarantine_key:
            raise ValueError(
                f"Manifest quarantine_key '{quarantine_key}' does not match '{expected_quarantine_key}'."
            )
        if quarantine_key != build_quarantine_dest_key(original_key):
            raise ValueError("Manifest quarantine_key does not match original_key.")

        ws_id = data.get("workspace_id")
        proj_id = data.get("project_id")
        size_bytes = data.get("size_bytes")
        sha256 = data.get("sha256")
        if (
            not isinstance(ws_id, int)
            or isinstance(ws_id, bool)
            or ws_id < 1
            or not isinstance(proj_id, int)
            or isinstance(proj_id, bool)
            or proj_id < 1
        ):
            raise ValueError("Manifest workspace_id and project_id must be positive integers.")
        parsed = parse_managed_storage_key(original_key)
        if parsed is None or (parsed[0], parsed[1]) != (ws_id, proj_id):
            raise ValueError("Manifest workspace/project ownership does not match original_key.")

        if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes < 0:
            raise ValueError("Manifest size_bytes must be a non-negative integer.")
        if not isinstance(sha256, str) or len(sha256) != 64:
            raise ValueError("Manifest sha256 must be a 64-character hex digest.")

        q_at_raw = data.get("quarantined_at")
        purge_at_raw = data.get("eligible_for_purge_at")
        if not isinstance(q_at_raw, str) or not isinstance(purge_at_raw, str):
            raise ValueError("Manifest timestamps must be ISO-8601 strings.")
        datetime.fromisoformat(q_at_raw)
        datetime.fromisoformat(purge_at_raw)

        exec_id = str(data.get("cleanup_execution_id", "")).strip()
        reason = str(data.get("reason", "")).strip()
        classification = str(data.get("classification", "")).strip()
        if not exec_id or not reason or not classification:
            raise ValueError("Manifest missing cleanup_execution_id, classification, or reason.")

        orig_lm = data.get("original_last_modified")
        if orig_lm is not None and not isinstance(orig_lm, str):
            raise ValueError("Manifest original_last_modified must be a string or null.")

        return cls(
            manifest_version=version,
            original_key=original_key,
            quarantine_key=quarantine_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=classification,
            size_bytes=size_bytes,
            sha256=sha256,
            original_last_modified=orig_lm,
            quarantined_at=q_at_raw,
            eligible_for_purge_at=purge_at_raw,
            cleanup_execution_id=exec_id,
            reason=reason,
            upload_token=data.get("upload_token"),
            dataset_id=data.get("dataset_id"),
            job_id=data.get("job_id"),
            run_id=data.get("run_id"),
        )


@dataclass(frozen=True)
class LifecycleActionItem:
    """Auditable outcome for a single lifecycle action target."""

    storage_key: str
    target_key: str | None
    workspace_id: int | None
    project_id: int | None
    action: str  # QUARANTINE | RECOVER | PURGE
    status: str  # QUARANTINED | RECOVERED | PURGED | DRY_RUN | SKIPPED | FAILED
    reason: str


@dataclass(frozen=True)
class LifecycleExecutionReport:
    """Summary of a bounded quarantine, recovery, or purge execution."""

    execution_id: str
    action: str
    dry_run: bool
    items: tuple[LifecycleActionItem, ...]
    succeeded_count: int
    skipped_count: int
    failed_count: int


def _is_project_protected_in_db(
    conn: Connection,
    *,
    workspace_id: int,
    project_id: int,
    now_utc: datetime,
) -> tuple[bool, str | None]:
    """Return (is_protected, reason) for (workspace_id, project_id) using authoritative DB state."""
    proj_row = conn.execute(
        select(
            projects_table.c.workspace_id,
            projects_table.c.deleted_at,
        ).where(projects_table.c.project_id == project_id)
    ).fetchone()
    if proj_row is None:
        return True, f"Project {project_id} record is missing; failing closed."
    if int(proj_row.workspace_id) != workspace_id:
        return True, f"Project {project_id} workspace mismatch."

    active_or_retry = conn.execute(
        select(etl_jobs_table.c.job_id, etl_jobs_table.c.status)
        .where(
            and_(
                etl_jobs_table.c.project_id == project_id,
                or_(
                    etl_jobs_table.c.status.in_(sorted(_ACTIVE_JOB_STATUSES)),
                    and_(
                        etl_jobs_table.c.status != "completed",
                        etl_jobs_table.c.attempt_count < etl_jobs_table.c.max_attempts,
                    ),
                ),
            )
        )
        .limit(1)
    ).fetchone()
    if active_or_retry is not None:
        return (
            True,
            f"Project {project_id} has active/retryable job {active_or_retry.job_id} ({active_or_retry.status}).",
        )

    lock_row = conn.execute(select_project_locks_stmt([project_id], now_utc)).fetchone()
    if lock_row is not None:
        return True, f"Project {project_id} holds an active execution lock."

    return False, None


def _revalidate_candidate_for_quarantine(
    conn: Connection,
    candidate: LifecycleCandidate,
    now_utc: datetime,
) -> tuple[bool, str | None]:
    """Revalidate ownership, active jobs, locks, and dataset/upload status right before mutation."""
    if (
        candidate.protected
        or not candidate.eligible_for_action
        or candidate.classification
        in {
            LifecycleClassification.UNKNOWN_OWNERSHIP,
            LifecycleClassification.PROTECTED_ACTIVE_JOB,
            LifecycleClassification.PROTECTED_RETRYABLE_JOB,
            LifecycleClassification.ACTIVE_REFERENCED,
            LifecycleClassification.QUARANTINED_ARTIFACT,
        }
    ):
        return False, "Candidate is protected or ineligible."

    if candidate.workspace_id is None or candidate.project_id is None:
        return False, "Missing workspace_id or project_id."

    protected, prot_reason = _is_project_protected_in_db(
        conn,
        workspace_id=candidate.workspace_id,
        project_id=candidate.project_id,
        now_utc=now_utc,
    )
    if protected:
        return False, prot_reason

    if candidate.dataset_id is not None:
        ds_row = conn.execute(
            select(
                datasets_table.c.dataset_id,
                datasets_table.c.dataset_type,
                datasets_table.c.storage_key,
            ).where(
                and_(
                    datasets_table.c.dataset_id == candidate.dataset_id,
                    datasets_table.c.workspace_id == candidate.workspace_id,
                    datasets_table.c.project_id == candidate.project_id,
                )
            )
        ).fetchone()
        if ds_row is None:
            return False, f"Dataset {candidate.dataset_id} record no longer matches."
        proj_deleted = conn.execute(
            select(projects_table.c.deleted_at).where(
                projects_table.c.project_id == candidate.project_id
            )
        ).scalar()
        if proj_deleted is None:
            latest_id = conn.execute(
                select(func.max(datasets_table.c.dataset_id)).where(
                    and_(
                        datasets_table.c.project_id == candidate.project_id,
                        datasets_table.c.dataset_type == ds_row.dataset_type,
                    )
                )
            ).scalar()
            if latest_id == candidate.dataset_id:
                return False, f"Dataset {candidate.dataset_id} is now the latest active dataset."

    if candidate.upload_token is not None:
        up_row = conn.execute(
            select(pending_uploads_table.c.expires_at).where(
                and_(
                    pending_uploads_table.c.upload_token == candidate.upload_token,
                    pending_uploads_table.c.workspace_id == candidate.workspace_id,
                    pending_uploads_table.c.project_id == candidate.project_id,
                )
            )
        ).fetchone()
        if up_row is None:
            return False, f"Pending upload {candidate.upload_token} no longer exists."
        exp = normalize_utc(up_row.expires_at)
        if exp is not None and now_utc < exp:
            return False, "Pending upload is no longer expired."

    return True, None


class StorageLifecycleService:
    """Staged Quarantine, Recovery, and Purge service with cooperative advisory locking."""

    def __init__(
        self,
        *,
        storage: StorageBackend,
        engine: Engine,
        policy: RetentionPolicy | None = None,
        temp_dir: Path | None = None,
    ) -> None:
        self._storage = storage
        self._engine = engine
        self._policy = policy or RetentionPolicy()
        self._discovery = LifecycleDiscoveryService(
            storage=storage,
            engine=engine,
            policy=self._policy,
            temp_dir=temp_dir,
        )
        self._temp_dir = temp_dir

    def quarantine(
        self,
        *,
        workspace_id: int | None = None,
        page_size: int = 100,
        batch_size: int = 100,
        max_items: int | None = None,
        dry_run: bool = True,
        now: datetime | None = None,
    ) -> LifecycleExecutionReport:
        """Quarantine eligible candidates without overwriting existing artifacts."""
        now_utc = normalize_utc(now) or datetime.now(timezone.utc)
        exec_id = uuid4().hex

        with CleanupAdvisoryLock(self._engine):
            report = self._discovery.discover(
                workspace_id=workspace_id,
                page_size=page_size,
                batch_size=batch_size,
                max_candidates=max_items,
                include_quarantined=False,
                include_temp_dirs=True,
                acquire_advisory_lock=False,
                now=now_utc,
            )

            items: list[LifecycleActionItem] = []
            for candidate in report.candidates:
                if (
                    not candidate.eligible_for_action
                    or candidate.protected
                    or candidate.classification
                    in {
                        LifecycleClassification.UNKNOWN_OWNERSHIP,
                        LifecycleClassification.PROTECTED_ACTIVE_JOB,
                        LifecycleClassification.PROTECTED_RETRYABLE_JOB,
                        LifecycleClassification.ACTIVE_REFERENCED,
                    }
                ):
                    items.append(
                        LifecycleActionItem(
                            storage_key=candidate.storage_key,
                            target_key=None,
                            workspace_id=candidate.workspace_id,
                            project_id=candidate.project_id,
                            action="QUARANTINE",
                            status="SKIPPED",
                            reason=candidate.skip_reason or candidate.reason,
                        )
                    )
                    continue

                if dry_run:
                    target = (
                        None
                        if candidate.storage_key.startswith("temp://")
                        else build_quarantine_dest_key(candidate.storage_key)
                    )
                    items.append(
                        LifecycleActionItem(
                            storage_key=candidate.storage_key,
                            target_key=target,
                            workspace_id=candidate.workspace_id,
                            project_id=candidate.project_id,
                            action="QUARANTINE",
                            status="DRY_RUN",
                            reason=candidate.reason,
                        )
                    )
                    continue

                if candidate.storage_key.startswith("temp://"):
                    items.append(
                        self._quarantine_temp_dir(candidate=candidate, now_utc=now_utc)
                    )
                else:
                    items.append(
                        self._quarantine_storage_object(
                            candidate=candidate,
                            exec_id=exec_id,
                            now_utc=now_utc,
                        )
                    )

        return self._summarize(exec_id, "QUARANTINE", dry_run, items)

    def _quarantine_temp_dir(
        self,
        *,
        candidate: LifecycleCandidate,
        now_utc: datetime,
    ) -> LifecycleActionItem:
        try:
            with self._engine.connect() as conn:
                ok, reason = _revalidate_candidate_for_quarantine(conn, candidate, now_utc)
        except SQLAlchemyError as exc:
            raise DiscoveryDatabaseError(
                f"Database revalidation failed before temp cleanup: {exc}"
            ) from exc

        if not ok:
            return LifecycleActionItem(
                storage_key=candidate.storage_key,
                target_key=None,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="SKIPPED",
                reason=reason or "Revalidation rejected temp cleanup.",
            )

        dir_name = candidate.storage_key.removeprefix("temp://")
        base_temp = self._discovery._temp_dir
        target = (base_temp / dir_name).resolve()
        if not target.is_relative_to(base_temp.resolve()) or target.is_symlink():
            return LifecycleActionItem(
                storage_key=candidate.storage_key,
                target_key=None,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason="Temp directory failed containment/symlink check.",
            )
        try:
            if target.exists():
                shutil.rmtree(target)
        except OSError as exc:
            return LifecycleActionItem(
                storage_key=candidate.storage_key,
                target_key=None,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason=f"Failed to remove abandoned temp dir: {exc}",
            )
        return LifecycleActionItem(
            storage_key=candidate.storage_key,
            target_key=None,
            workspace_id=candidate.workspace_id,
            project_id=candidate.project_id,
            action="QUARANTINE",
            status="QUARANTINED",
            reason="Removed abandoned local temp directory after DB revalidation.",
        )

    def _quarantine_storage_object(
        self,
        *,
        candidate: LifecycleCandidate,
        exec_id: str,
        now_utc: datetime,
    ) -> LifecycleActionItem:
        assert candidate.workspace_id is not None and candidate.project_id is not None
        orig_key = candidate.storage_key
        q_key = build_quarantine_dest_key(orig_key)
        manifest_key = build_manifest_key(q_key)

        # 1. Pre-mutation DB revalidation
        try:
            with self._engine.connect() as conn:
                ok, reason = _revalidate_candidate_for_quarantine(conn, candidate, now_utc)
        except SQLAlchemyError as exc:
            raise DiscoveryDatabaseError(
                f"Database revalidation failed before quarantining '{orig_key}': {exc}"
            ) from exc

        if not ok:
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="SKIPPED",
                reason=reason or "Revalidation rejected quarantine.",
            )

        # 2. Verify source metadata & hash
        try:
            src_meta = self._storage.get_metadata(orig_key)
        except StorageObjectNotFoundError:
            # Check if an earlier run already completed copy + manifest
            if self._storage.exists(q_key) and self._storage.exists(manifest_key):
                try:
                    QuarantineManifest.from_json_bytes(
                        self._storage.get_bytes(manifest_key),
                        expected_quarantine_key=q_key,
                    )
                    return LifecycleActionItem(
                        storage_key=orig_key,
                        target_key=q_key,
                        workspace_id=candidate.workspace_id,
                        project_id=candidate.project_id,
                        action="QUARANTINE",
                        status="SKIPPED",
                        reason="Already quarantined with verified manifest (idempotent).",
                    )
                except (StorageError, ValueError):
                    pass
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason="Source object disappeared before quarantine copy.",
            )
        except StorageError as exc:
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason=f"Source metadata lookup failed: {exc}",
            )

        if candidate.size_bytes is not None and src_meta.size_bytes != candidate.size_bytes:
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason="Source object size changed during processing; preserving original.",
            )

        try:
            src_bytes = self._storage.get_bytes(orig_key)
        except StorageError as exc:
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason=f"Failed reading source object for integrity hash: {exc}",
            )
        if len(src_bytes) != src_meta.size_bytes:
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason="Source object size changed while reading bytes; preserving original.",
            )
        src_sha256 = _sha256_hex(src_bytes)

        # 3. Copy to quarantine (or safely resume if quarantine_key already exists)
        copied_in_this_run = False
        manifest_verified = False
        try:
            if not self._storage.exists(q_key):
                self._storage.copy_object(orig_key, q_key, overwrite=False)
                copied_in_this_run = True
            else:
                # Destination exists: inspect for safe interrupted-run resume vs unrelated conflict
                q_meta = self._storage.get_metadata(q_key)
                if q_meta.size_bytes != src_meta.size_bytes:
                    return LifecycleActionItem(
                        storage_key=orig_key,
                        target_key=q_key,
                        workspace_id=candidate.workspace_id,
                        project_id=candidate.project_id,
                        action="QUARANTINE",
                        status="FAILED",
                        reason="Quarantine destination already contains an object with different size.",
                    )
                q_bytes = self._storage.get_bytes(q_key)
                if _sha256_hex(q_bytes) != src_sha256:
                    return LifecycleActionItem(
                        storage_key=orig_key,
                        target_key=q_key,
                        workspace_id=candidate.workspace_id,
                        project_id=candidate.project_id,
                        action="QUARANTINE",
                        status="FAILED",
                        reason="Quarantine destination already contains an unrelated object (hash mismatch).",
                    )
                if self._storage.exists(manifest_key):
                    try:
                        existing_m = QuarantineManifest.from_json_bytes(
                            self._storage.get_bytes(manifest_key),
                            expected_quarantine_key=q_key,
                        )
                        if existing_m.sha256 == src_sha256 and existing_m.size_bytes == src_meta.size_bytes:
                            manifest_verified = True
                    except (StorageError, ValueError):
                        manifest_verified = False

            # Verify destination existence, size, and integrity
            q_meta = self._storage.get_metadata(q_key)
            if q_meta.size_bytes != src_meta.size_bytes:
                raise StorageError(
                    f"Quarantine size mismatch: expected {src_meta.size_bytes}, got {q_meta.size_bytes}."
                )
            if _sha256_hex(self._storage.get_bytes(q_key)) != src_sha256:
                raise StorageError("Quarantine integrity hash mismatch after copy.")
        except (StorageConflictError, StorageError) as exc:
            if copied_in_this_run:
                try:
                    self._storage.delete(q_key)
                except StorageError:
                    pass
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason=f"Quarantine copy/verification failed (original preserved): {exc}",
            )

        # 4. Write and verify manifest
        if not manifest_verified:
            eligible_purge_at = now_utc + timedelta(days=self._policy.quarantine_recovery_days)
            orig_lm_iso = (
                src_meta.last_modified.isoformat() if src_meta.last_modified is not None else None
            )
            manifest = QuarantineManifest(
                manifest_version=QUARANTINE_MANIFEST_VERSION,
                original_key=orig_key,
                quarantine_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                classification=candidate.classification.value,
                size_bytes=src_meta.size_bytes,
                sha256=src_sha256,
                original_last_modified=orig_lm_iso,
                quarantined_at=now_utc.isoformat(),
                eligible_for_purge_at=eligible_purge_at.isoformat(),
                cleanup_execution_id=exec_id,
                reason=candidate.reason,
                upload_token=candidate.upload_token,
                dataset_id=candidate.dataset_id,
                job_id=candidate.job_id,
                run_id=candidate.run_id,
            )
            try:
                self._storage.put_bytes(manifest_key, manifest.to_json_bytes())
                QuarantineManifest.from_json_bytes(
                    self._storage.get_bytes(manifest_key),
                    expected_quarantine_key=q_key,
                )
            except (StorageError, ValueError) as exc:
                return LifecycleActionItem(
                    storage_key=orig_key,
                    target_key=q_key,
                    workspace_id=candidate.workspace_id,
                    project_id=candidate.project_id,
                    action="QUARANTINE",
                    status="FAILED",
                    reason=f"Manifest creation/verification failed (original preserved): {exc}",
                )

        # 5. Final DB revalidation right before removing original
        try:
            with self._engine.connect() as conn:
                ok_final, reason_final = _revalidate_candidate_for_quarantine(
                    conn, candidate, now_utc
                )
        except SQLAlchemyError as exc:
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason=f"Final DB revalidation failed before deleting original (both preserved): {exc}",
            )

        if not ok_final:
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="SKIPPED",
                reason=f"Final revalidation aborted original deletion (both preserved): {reason_final}",
            )

        try:
            self._storage.delete(orig_key)
        except StorageError as exc:
            return LifecycleActionItem(
                storage_key=orig_key,
                target_key=q_key,
                workspace_id=candidate.workspace_id,
                project_id=candidate.project_id,
                action="QUARANTINE",
                status="FAILED",
                reason=f"Original deletion failed after quarantine & manifest succeeded (recoverable on rerun): {exc}",
            )

        if candidate.upload_token is not None:
            try:
                with self._engine.begin() as conn:
                    conn.execute(
                        delete(pending_uploads_table).where(
                            and_(
                                pending_uploads_table.c.upload_token == candidate.upload_token,
                                pending_uploads_table.c.workspace_id == candidate.workspace_id,
                                pending_uploads_table.c.project_id == candidate.project_id,
                            )
                        )
                    )
            except SQLAlchemyError as exc:
                logger.warning(
                    "Quarantined expired upload '%s' but failed deleting pending_uploads row: %s",
                    orig_key,
                    exc,
                )

        return LifecycleActionItem(
            storage_key=orig_key,
            target_key=q_key,
            workspace_id=candidate.workspace_id,
            project_id=candidate.project_id,
            action="QUARANTINE",
            status="QUARANTINED",
            reason="Quarantined and verified with sidecar manifest.",
        )

    def recover(
        self,
        *,
        workspace_id: int | None = None,
        original_key: str | None = None,
        page_size: int = 100,
        max_items: int | None = None,
        dry_run: bool = True,
    ) -> LifecycleExecutionReport:
        """Recover quarantined objects back to their verified original keys."""
        exec_id = uuid4().hex
        prefix = _QUARANTINE_PREFIX
        if workspace_id is not None:
            if workspace_id < 1:
                raise ValueError("workspace_id must be at least 1.")
            prefix = f"{_QUARANTINE_PREFIX}workspaces/{workspace_id}/"
        if original_key is not None:
            q_target = build_quarantine_dest_key(original_key)
            if workspace_id is not None:
                parsed = parse_managed_storage_key(StorageBackend.validate_storage_key(original_key))
                if parsed is None or parsed[0] != workspace_id:
                    raise ValueError("original_key does not belong to the requested workspace_id.")
            prefix = q_target

        items: list[LifecycleActionItem] = []
        with CleanupAdvisoryLock(self._engine):
            seen = 0
            for obj in self._storage.iter_objects(prefix, page_size=page_size):
                if obj.storage_key.endswith(_LIFECYCLE_SIDECAR_SUFFIX):
                    continue
                if original_key is not None and obj.storage_key != build_quarantine_dest_key(original_key):
                    continue
                if max_items is not None and seen >= max_items:
                    break
                seen += 1
                items.append(
                    self._recover_single(
                        quarantine_key=obj.storage_key,
                        workspace_id=workspace_id,
                        dry_run=dry_run,
                    )
                )

            if original_key is not None and seen == 0:
                items.append(
                    LifecycleActionItem(
                        storage_key=build_quarantine_dest_key(original_key),
                        target_key=original_key,
                        workspace_id=workspace_id,
                        project_id=None,
                        action="RECOVER",
                        status="FAILED",
                        reason="Quarantined object not found.",
                    )
                )

        return self._summarize(exec_id, "RECOVER", dry_run, items)

    def _recover_single(
        self,
        *,
        quarantine_key: str,
        workspace_id: int | None,
        dry_run: bool,
    ) -> LifecycleActionItem:
        manifest_key = build_manifest_key(quarantine_key)
        try:
            manifest = QuarantineManifest.from_json_bytes(
                self._storage.get_bytes(manifest_key),
                expected_quarantine_key=quarantine_key,
            )
        except (StorageError, ValueError) as exc:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=None,
                workspace_id=workspace_id,
                project_id=None,
                action="RECOVER",
                status="FAILED",
                reason=f"Invalid or missing quarantine manifest: {exc}",
            )

        if workspace_id is not None and manifest.workspace_id != workspace_id:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="RECOVER",
                status="SKIPPED",
                reason="Workspace ownership mismatch.",
            )

        try:
            with self._engine.connect() as conn:
                proj_ws = conn.execute(
                    select(projects_table.c.workspace_id).where(
                        projects_table.c.project_id == manifest.project_id
                    )
                ).scalar()
        except SQLAlchemyError as exc:
            raise DiscoveryDatabaseError(
                f"Database unavailable during recovery ownership check: {exc}"
            ) from exc

        if proj_ws is None or int(proj_ws) != manifest.workspace_id:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="RECOVER",
                status="FAILED",
                reason="Authoritative project ownership missing or mismatched in database.",
            )

        try:
            q_meta = self._storage.get_metadata(quarantine_key)
            q_bytes = self._storage.get_bytes(quarantine_key)
        except StorageError as exc:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="RECOVER",
                status="FAILED",
                reason=f"Quarantined payload unreadable: {exc}",
            )

        if q_meta.size_bytes != manifest.size_bytes or _sha256_hex(q_bytes) != manifest.sha256:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="RECOVER",
                status="FAILED",
                reason="Quarantined payload size or SHA-256 mismatch; preserving quarantine copy.",
            )

        orig_key = manifest.original_key
        already_restored = False
        if self._storage.exists(orig_key):
            try:
                orig_meta = self._storage.get_metadata(orig_key)
                orig_bytes = self._storage.get_bytes(orig_key)
                if (
                    orig_meta.size_bytes == manifest.size_bytes
                    and _sha256_hex(orig_bytes) == manifest.sha256
                ):
                    already_restored = True
                else:
                    return LifecycleActionItem(
                        storage_key=quarantine_key,
                        target_key=orig_key,
                        workspace_id=manifest.workspace_id,
                        project_id=manifest.project_id,
                        action="RECOVER",
                        status="FAILED",
                        reason="Original destination already exists with different content; refusing overwrite.",
                    )
            except StorageError as exc:
                return LifecycleActionItem(
                    storage_key=quarantine_key,
                    target_key=orig_key,
                    workspace_id=manifest.workspace_id,
                    project_id=manifest.project_id,
                    action="RECOVER",
                    status="FAILED",
                    reason=f"Failed checking existing destination: {exc}",
                )

        if dry_run:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=orig_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="RECOVER",
                status="DRY_RUN",
                reason=(
                    "Interrupted recovery ready to finalize quarantine cleanup."
                    if already_restored
                    else "Quarantined object verified and eligible for recovery."
                ),
            )

        if not already_restored:
            try:
                restored_meta = self._storage.copy_object(
                    quarantine_key, orig_key, overwrite=False
                )
                restored_bytes = self._storage.get_bytes(orig_key)
                if (
                    restored_meta.size_bytes != manifest.size_bytes
                    or _sha256_hex(restored_bytes) != manifest.sha256
                ):
                    raise StorageError("Restored object size/hash verification failed.")
            except (StorageConflictError, StorageError) as exc:
                return LifecycleActionItem(
                    storage_key=quarantine_key,
                    target_key=orig_key,
                    workspace_id=manifest.workspace_id,
                    project_id=manifest.project_id,
                    action="RECOVER",
                    status="FAILED",
                    reason=f"Recovery copy/verification failed (quarantine preserved): {exc}",
                )

        try:
            self._storage.delete(manifest_key)
            self._storage.delete(quarantine_key)
        except StorageError as exc:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=orig_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="RECOVER",
                status="FAILED",
                reason=f"Original restored and verified, but quarantine cleanup failed (rerunnable): {exc}",
            )

        return LifecycleActionItem(
            storage_key=quarantine_key,
            target_key=orig_key,
            workspace_id=manifest.workspace_id,
            project_id=manifest.project_id,
            action="RECOVER",
            status="RECOVERED",
            reason="Recovered and verified original object; quarantine removed.",
        )

    def purge(
        self,
        *,
        workspace_id: int | None = None,
        page_size: int = 100,
        max_items: int | None = None,
        dry_run: bool = True,
        now: datetime | None = None,
    ) -> LifecycleExecutionReport:
        """Explicitly purge quarantined objects past the configured recovery window."""
        now_utc = normalize_utc(now) or datetime.now(timezone.utc)
        exec_id = uuid4().hex
        prefix = (
            f"{_QUARANTINE_PREFIX}workspaces/{workspace_id}/"
            if workspace_id is not None
            else _QUARANTINE_PREFIX
        )
        if workspace_id is not None and workspace_id < 1:
            raise ValueError("workspace_id must be at least 1.")

        items: list[LifecycleActionItem] = []
        with CleanupAdvisoryLock(self._engine):
            seen = 0
            for obj in self._storage.iter_objects(prefix, page_size=page_size):
                if obj.storage_key.endswith(_LIFECYCLE_SIDECAR_SUFFIX):
                    continue
                if max_items is not None and seen >= max_items:
                    break
                seen += 1
                items.append(
                    self._purge_single(
                        quarantine_key=obj.storage_key,
                        workspace_id=workspace_id,
                        dry_run=dry_run,
                        now_utc=now_utc,
                    )
                )

        return self._summarize(exec_id, "PURGE", dry_run, items)

    def _purge_single(
        self,
        *,
        quarantine_key: str,
        workspace_id: int | None,
        dry_run: bool,
        now_utc: datetime,
    ) -> LifecycleActionItem:
        manifest_key = build_manifest_key(quarantine_key)
        try:
            manifest = QuarantineManifest.from_json_bytes(
                self._storage.get_bytes(manifest_key),
                expected_quarantine_key=quarantine_key,
            )
        except (StorageError, ValueError) as exc:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=None,
                workspace_id=workspace_id,
                project_id=None,
                action="PURGE",
                status="SKIPPED",
                reason=f"Refusing purge without valid manifest: {exc}",
            )

        if workspace_id is not None and manifest.workspace_id != workspace_id:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="PURGE",
                status="SKIPPED",
                reason="Workspace ownership mismatch.",
            )

        try:
            with self._engine.connect() as conn:
                protected, prot_reason = _is_project_protected_in_db(
                    conn,
                    workspace_id=manifest.workspace_id,
                    project_id=manifest.project_id,
                    now_utc=now_utc,
                )
        except SQLAlchemyError as exc:
            raise DiscoveryDatabaseError(
                f"Database revalidation failed before purge: {exc}"
            ) from exc

        if protected:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="PURGE",
                status="SKIPPED",
                reason=prot_reason or "Protected by active project/job/lock.",
            )

        q_at = normalize_utc(datetime.fromisoformat(manifest.quarantined_at))
        manifest_purge_at = normalize_utc(datetime.fromisoformat(manifest.eligible_for_purge_at))
        assert q_at is not None and manifest_purge_at is not None
        policy_purge_at = q_at + timedelta(days=self._policy.quarantine_recovery_days)
        effective_purge_at = max(manifest_purge_at, policy_purge_at)
        if now_utc < effective_purge_at:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="PURGE",
                status="SKIPPED",
                reason=f"Within {self._policy.quarantine_recovery_days}d quarantine recovery window (eligible at {effective_purge_at.isoformat()}).",
            )

        if dry_run:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="PURGE",
                status="DRY_RUN",
                reason=f"Eligible for permanent purge (past {effective_purge_at.isoformat()}).",
            )

        try:
            self._storage.delete(quarantine_key)
            self._storage.delete(manifest_key)
        except StorageError as exc:
            return LifecycleActionItem(
                storage_key=quarantine_key,
                target_key=manifest.original_key,
                workspace_id=manifest.workspace_id,
                project_id=manifest.project_id,
                action="PURGE",
                status="FAILED",
                reason=f"Purge storage deletion failed: {exc}",
            )

        return LifecycleActionItem(
            storage_key=quarantine_key,
            target_key=manifest.original_key,
            workspace_id=manifest.workspace_id,
            project_id=manifest.project_id,
            action="PURGE",
            status="PURGED",
            reason="Permanently purged after quarantine recovery window expired.",
        )

    @staticmethod
    def _summarize(
        exec_id: str,
        action: str,
        dry_run: bool,
        items: list[LifecycleActionItem],
    ) -> LifecycleExecutionReport:
        succeeded = sum(
            1 for item in items if item.status in {"QUARANTINED", "RECOVERED", "PURGED", "DRY_RUN"}
        )
        skipped = sum(1 for item in items if item.status == "SKIPPED")
        failed = sum(1 for item in items if item.status == "FAILED")
        return LifecycleExecutionReport(
            execution_id=exec_id,
            action=action,
            dry_run=dry_run,
            items=tuple(items),
            succeeded_count=succeeded,
            skipped_count=skipped,
            failed_count=failed,
        )
