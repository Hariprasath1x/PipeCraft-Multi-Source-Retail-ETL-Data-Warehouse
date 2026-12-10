"""Read-only storage lifecycle candidate discovery and retention evaluation (STR-02 Phase 2)."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

import backend.app.repositories.platform_repo  # noqa: F401
from backend.app.repositories.sqlalchemy_platform_repo import (
    datasets_table,
    etl_jobs_table,
    etl_pipeline_runs_table,
    pending_uploads_table,
    projects_table,
)
from backend.app.storage.base import (
    StorageBackend,
    StorageError,
    StorageObjectNotFoundError,
    StoredObjectSummary,
)
from backend.app.storage.coordination import CleanupAdvisoryLock
from backend.app.storage.retention import (
    LifecycleClassification,
    RetentionPolicy,
    evaluate_retention,
    normalize_utc,
)
from src.load.quality_loader import etl_run_source_quality_table
from src.utils.logger import get_logger

logger = get_logger(__name__)

_MANAGED_KEY_RE = re.compile(
    r"^workspaces/(?P<workspace_id>\d+)/projects/(?P<project_id>\d+)/(?P<kind>datasets|quarantine)/(?P<rest>.+)$"
)
_TEMP_DIR_RE = re.compile(r"^pipecraft_job_(?P<job_id>\d+)_")
_ACTIVE_JOB_STATUSES: frozenset[str] = frozenset(
    {"queued", "validating", "extracting", "transforming", "loading"}
)
_TERMINAL_JOB_STATUSES: frozenset[str] = frozenset({"completed", "failed"})
_QUARANTINE_PREFIX = "lifecycle-quarantine/"
_LIFECYCLE_SIDECAR_SUFFIX = ".lifecycle.json"


class DiscoveryDatabaseError(RuntimeError):
    """Raised when authoritative database metadata cannot be queried safely."""


@dataclass(frozen=True)
class LifecycleCandidate:
    """Immutable discovery record for a storage or temp lifecycle candidate."""

    storage_key: str
    workspace_id: int | None
    project_id: int | None
    classification: LifecycleClassification
    size_bytes: int | None
    last_modified: datetime | None
    job_id: int | None
    run_id: int | None
    upload_token: str | None
    dataset_id: int | None
    protected: bool
    eligible_for_action: bool
    eligible_at: datetime | None
    reason: str
    skip_reason: str | None = None


@dataclass(frozen=True)
class DiscoveryReport:
    """Bounded dry-run summary of discovered storage lifecycle candidates."""

    candidates: tuple[LifecycleCandidate, ...]
    total_scanned: int
    protected_count: int
    eligible_count: int
    skipped_count: int
    counts_by_classification: dict[str, int]
    truncated: bool


def parse_managed_storage_key(storage_key: str) -> tuple[int, int, str] | None:
    """Return (workspace_id, project_id, kind) for managed keys, else None."""
    match = _MANAGED_KEY_RE.match(storage_key)
    if match is None:
        return None
    return (
        int(match.group("workspace_id")),
        int(match.group("project_id")),
        match.group("kind"),
    )


@dataclass
class _BatchDbContext:
    projects: dict[int, dict[str, Any]]
    active_job_by_project: dict[int, dict[str, Any]]
    retryable_job_by_project: dict[int, dict[str, Any]]
    active_lock_by_project: dict[int, datetime]
    pending_uploads_by_key: dict[str, dict[str, Any]]
    datasets_by_key: dict[str, dict[str, Any]]
    latest_dataset_ids: set[int]
    quality_by_key: dict[str, dict[str, Any]]


def _load_batch_db_context(
    conn: Connection,
    *,
    storage_keys: list[str],
    project_ids: set[int],
    now_utc: datetime,
) -> _BatchDbContext:
    projects: dict[int, dict[str, Any]] = {}
    active_job_by_project: dict[int, dict[str, Any]] = {}
    retryable_job_by_project: dict[int, dict[str, Any]] = {}
    active_lock_by_project: dict[int, datetime] = {}
    pending_uploads_by_key: dict[str, dict[str, Any]] = {}
    datasets_by_key: dict[str, dict[str, Any]] = {}
    latest_dataset_ids: set[int] = set()
    quality_by_key: dict[str, dict[str, Any]] = {}

    if storage_keys:
        for row in conn.execute(
            select(
                pending_uploads_table.c.upload_token,
                pending_uploads_table.c.workspace_id,
                pending_uploads_table.c.project_id,
                pending_uploads_table.c.storage_key,
                pending_uploads_table.c.uploaded_size_bytes,
                pending_uploads_table.c.expires_at,
                pending_uploads_table.c.created_at,
            ).where(pending_uploads_table.c.storage_key.in_(storage_keys))
        ):
            pending_uploads_by_key[str(row.storage_key)] = {
                "upload_token": str(row.upload_token),
                "workspace_id": int(row.workspace_id),
                "project_id": int(row.project_id),
                "uploaded_size_bytes": row.uploaded_size_bytes,
                "expires_at": normalize_utc(row.expires_at),
                "created_at": normalize_utc(row.created_at),
            }
            project_ids.add(int(row.project_id))

        for row in conn.execute(
            select(
                datasets_table.c.dataset_id,
                datasets_table.c.workspace_id,
                datasets_table.c.project_id,
                datasets_table.c.dataset_type,
                datasets_table.c.storage_key,
                datasets_table.c.status,
                datasets_table.c.created_at,
            ).where(datasets_table.c.storage_key.in_(storage_keys))
        ):
            datasets_by_key[str(row.storage_key)] = {
                "dataset_id": int(row.dataset_id),
                "workspace_id": int(row.workspace_id),
                "project_id": int(row.project_id),
                "dataset_type": str(row.dataset_type),
                "status": str(row.status),
                "created_at": normalize_utc(row.created_at),
            }
            project_ids.add(int(row.project_id))

        for row in conn.execute(
            select(
                etl_run_source_quality_table.c.quality_id,
                etl_run_source_quality_table.c.workspace_id,
                etl_run_source_quality_table.c.project_id,
                etl_run_source_quality_table.c.run_id,
                etl_run_source_quality_table.c.job_id,
                etl_run_source_quality_table.c.quarantine_storage_key,
                etl_pipeline_runs_table.c.status.label("run_status"),
                etl_pipeline_runs_table.c.finished_at.label("run_finished_at"),
            )
            .select_from(
                etl_run_source_quality_table.outerjoin(
                    etl_pipeline_runs_table,
                    etl_run_source_quality_table.c.run_id == etl_pipeline_runs_table.c.run_id,
                )
            )
            .where(etl_run_source_quality_table.c.quarantine_storage_key.in_(storage_keys))
        ):
            quality_by_key[str(row.quarantine_storage_key)] = {
                "quality_id": int(row.quality_id),
                "workspace_id": int(row.workspace_id),
                "project_id": int(row.project_id),
                "run_id": int(row.run_id),
                "job_id": int(row.job_id) if row.job_id is not None else None,
                "run_status": str(row.run_status) if row.run_status is not None else None,
                "run_finished_at": normalize_utc(row.run_finished_at),
            }
            project_ids.add(int(row.project_id))

    if project_ids:
        proj_list = sorted(project_ids)
        for row in conn.execute(
            select(
                projects_table.c.project_id,
                projects_table.c.workspace_id,
                projects_table.c.deleted_at,
            ).where(projects_table.c.project_id.in_(proj_list))
        ):
            projects[int(row.project_id)] = {
                "workspace_id": int(row.workspace_id),
                "deleted_at": normalize_utc(row.deleted_at),
            }

        for row in conn.execute(
            select(
                etl_jobs_table.c.job_id,
                etl_jobs_table.c.workspace_id,
                etl_jobs_table.c.project_id,
                etl_jobs_table.c.run_id,
                etl_jobs_table.c.status,
                etl_jobs_table.c.attempt_count,
                etl_jobs_table.c.max_attempts,
            ).where(
                and_(
                    etl_jobs_table.c.project_id.in_(proj_list),
                    or_(
                        etl_jobs_table.c.status.in_(sorted(_ACTIVE_JOB_STATUSES)),
                        and_(
                            etl_jobs_table.c.status != "completed",
                            etl_jobs_table.c.attempt_count < etl_jobs_table.c.max_attempts,
                        ),
                    ),
                )
            )
        ):
            pid = int(row.project_id)
            status = str(row.status)
            job_info = {
                "job_id": int(row.job_id),
                "workspace_id": int(row.workspace_id),
                "run_id": int(row.run_id) if row.run_id is not None else None,
                "status": status,
                "attempt_count": int(row.attempt_count),
                "max_attempts": int(row.max_attempts),
            }
            if status in _ACTIVE_JOB_STATUSES:
                active_job_by_project.setdefault(pid, job_info)
            else:
                retryable_job_by_project.setdefault(pid, job_info)

        for row in conn.execute(
            select(
                func.coalesce(
                    # project_execution_locks has (project_id, expires_at)
                    # accessed via text/table-free select below
                    projects_table.c.project_id,
                    0,
                )
            ).where(False)
        ):
            pass

        lock_rows = conn.execute(
            select_project_locks_stmt(proj_list, now_utc)
        ).fetchall()
        for row in lock_rows:
            active_lock_by_project[int(row[0])] = normalize_utc(row[1]) or now_utc

        # Latest dataset per (project_id, dataset_type) is always protected as active
        latest_rows = conn.execute(
            select(func.max(datasets_table.c.dataset_id))
            .where(datasets_table.c.project_id.in_(proj_list))
            .group_by(datasets_table.c.project_id, datasets_table.c.dataset_type)
        ).fetchall()
        latest_dataset_ids = {int(r[0]) for r in latest_rows if r[0] is not None}

    return _BatchDbContext(
        projects=projects,
        active_job_by_project=active_job_by_project,
        retryable_job_by_project=retryable_job_by_project,
        active_lock_by_project=active_lock_by_project,
        pending_uploads_by_key=pending_uploads_by_key,
        datasets_by_key=datasets_by_key,
        latest_dataset_ids=latest_dataset_ids,
        quality_by_key=quality_by_key,
    )


def select_project_locks_stmt(project_ids: list[int], now_utc: datetime) -> Any:
    """Build parameterized SQLAlchemy Core query for active project execution locks."""
    from sqlalchemy import BigInteger, Column, DateTime, MetaData, Table

    locks_table = Table(
        "project_execution_locks",
        MetaData(schema="platform"),
        Column("project_id", BigInteger, primary_key=True),
        Column("expires_at", DateTime(timezone=True), nullable=False),
    )
    return select(locks_table.c.project_id, locks_table.c.expires_at).where(
        and_(
            locks_table.c.project_id.in_(project_ids),
            locks_table.c.expires_at > now_utc,
        )
    )


def _classify_quarantined_object(
    obj: StoredObjectSummary,
    *,
    storage: StorageBackend,
    now_utc: datetime,
    policy: RetentionPolicy,
) -> LifecycleCandidate:
    sidecar_key = f"{obj.storage_key}{_LIFECYCLE_SIDECAR_SUFFIX}"
    try:
        raw = storage.get_bytes(sidecar_key)
        meta = json.loads(raw.decode("utf-8"))
    except (StorageObjectNotFoundError, StorageError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=None,
            project_id=None,
            classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
            size_bytes=obj.size_bytes,
            last_modified=normalize_utc(obj.last_modified),
            job_id=None,
            run_id=None,
            upload_token=None,
            dataset_id=None,
            protected=True,
            eligible_for_action=False,
            eligible_at=None,
            reason="Quarantined object lacks readable lifecycle sidecar metadata.",
            skip_reason=f"Missing or invalid lifecycle sidecar: {exc}",
        )

    ws_id = meta.get("workspace_id")
    proj_id = meta.get("project_id")
    raw_q_at = meta.get("quarantined_at")
    q_at: datetime | None = None
    if isinstance(raw_q_at, str):
        try:
            q_at = normalize_utc(datetime.fromisoformat(raw_q_at))
        except ValueError:
            q_at = None

    retention = evaluate_retention(
        LifecycleClassification.QUARANTINED_ARTIFACT,
        reference_time=q_at,
        now=now_utc,
        policy=policy,
        is_protected=False,
    )
    return LifecycleCandidate(
        storage_key=obj.storage_key,
        workspace_id=int(ws_id) if isinstance(ws_id, int) else None,
        project_id=int(proj_id) if isinstance(proj_id, int) else None,
        classification=LifecycleClassification.QUARANTINED_ARTIFACT,
        size_bytes=obj.size_bytes,
        last_modified=normalize_utc(obj.last_modified),
        job_id=None,
        run_id=None,
        upload_token=None,
        dataset_id=None,
        protected=False,
        eligible_for_action=retention.eligible,
        eligible_at=retention.eligible_at,
        reason=retention.reason,
        skip_reason=None,
    )


def _classify_managed_object(
    obj: StoredObjectSummary,
    *,
    ctx: _BatchDbContext,
    now_utc: datetime,
    policy: RetentionPolicy,
) -> LifecycleCandidate:
    parsed = parse_managed_storage_key(obj.storage_key)
    obj_mtime = normalize_utc(obj.last_modified)
    if parsed is None:
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=None,
            project_id=None,
            classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=None,
            run_id=None,
            upload_token=None,
            dataset_id=None,
            protected=True,
            eligible_for_action=False,
            eligible_at=None,
            reason="Object key does not match managed workspace/project ownership structure.",
            skip_reason="Ambiguous or unmanaged storage key path.",
        )

    ws_id, proj_id, _kind = parsed

    # 1. Active or retryable job / active project execution lock protection
    active_job = ctx.active_job_by_project.get(proj_id)
    if active_job is not None:
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.PROTECTED_ACTIVE_JOB,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=active_job["job_id"],
            run_id=active_job["run_id"],
            upload_token=None,
            dataset_id=None,
            protected=True,
            eligible_for_action=False,
            eligible_at=None,
            reason=f"Project {proj_id} has active job {active_job['job_id']} ({active_job['status']}).",
            skip_reason="Protected by active job.",
        )

    if proj_id in ctx.active_lock_by_project:
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.PROTECTED_ACTIVE_JOB,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=None,
            run_id=None,
            upload_token=None,
            dataset_id=None,
            protected=True,
            eligible_for_action=False,
            eligible_at=None,
            reason=f"Project {proj_id} holds an active execution lock.",
            skip_reason="Protected by active project execution lock.",
        )

    retry_job = ctx.retryable_job_by_project.get(proj_id)
    if retry_job is not None:
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.PROTECTED_RETRYABLE_JOB,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=retry_job["job_id"],
            run_id=retry_job["run_id"],
            upload_token=None,
            dataset_id=None,
            protected=True,
            eligible_for_action=False,
            eligible_at=None,
            reason=f"Project {proj_id} has retryable job {retry_job['job_id']}.",
            skip_reason="Protected by retryable job.",
        )

    project_row = ctx.projects.get(proj_id)
    if project_row is not None and project_row["workspace_id"] != ws_id:
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=None,
            run_id=None,
            upload_token=None,
            dataset_id=None,
            protected=True,
            eligible_for_action=False,
            eligible_at=None,
            reason="Key workspace_id does not match authoritative project.workspace_id.",
            skip_reason="Workspace ownership mismatch.",
        )

    # 2. Pending uploads
    upload = ctx.pending_uploads_by_key.get(obj.storage_key)
    if upload is not None:
        if (upload["workspace_id"], upload["project_id"]) != (ws_id, proj_id):
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=None,
                run_id=None,
                upload_token=upload["upload_token"],
                dataset_id=None,
                protected=True,
                eligible_for_action=False,
                eligible_at=None,
                reason="Pending upload ownership does not match storage key.",
                skip_reason="Upload ownership mismatch.",
            )
        expires_at = upload["expires_at"]
        if expires_at is not None and now_utc < expires_at:
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.ACTIVE_REFERENCED,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=None,
                run_id=None,
                upload_token=upload["upload_token"],
                dataset_id=None,
                protected=True,
                eligible_for_action=False,
                eligible_at=None,
                reason="Pending upload has not expired.",
                skip_reason="Active upload window.",
            )
        is_reserved = upload["uploaded_size_bytes"] == -1
        retention = evaluate_retention(
            LifecycleClassification.ABANDONED_UPLOAD,
            reference_time=expires_at,
            now=now_utc,
            policy=policy,
            is_protected=False,
            is_reserved_upload=is_reserved,
        )
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.ABANDONED_UPLOAD,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=None,
            run_id=None,
            upload_token=upload["upload_token"],
            dataset_id=None,
            protected=False,
            eligible_for_action=retention.eligible,
            eligible_at=retention.eligible_at,
            reason=retention.reason,
        )

    # 3. Datasets
    dataset = ctx.datasets_by_key.get(obj.storage_key)
    if dataset is not None:
        if (dataset["workspace_id"], dataset["project_id"]) != (ws_id, proj_id):
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=None,
                run_id=None,
                upload_token=None,
                dataset_id=dataset["dataset_id"],
                protected=True,
                eligible_for_action=False,
                eligible_at=None,
                reason="Dataset ownership does not match storage key.",
                skip_reason="Dataset ownership mismatch.",
            )
        if project_row is None:
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=None,
                run_id=None,
                upload_token=None,
                dataset_id=dataset["dataset_id"],
                protected=True,
                eligible_for_action=False,
                eligible_at=None,
                reason="Project record is missing; refusing to assume dataset is safe to clean.",
                skip_reason="Missing project record.",
            )
        if project_row["deleted_at"] is not None:
            retention = evaluate_retention(
                LifecycleClassification.DELETED_PROJECT_OR_RUN_ARTIFACT,
                reference_time=project_row["deleted_at"],
                now=now_utc,
                policy=policy,
                is_protected=False,
            )
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.DELETED_PROJECT_OR_RUN_ARTIFACT,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=None,
                run_id=None,
                upload_token=None,
                dataset_id=dataset["dataset_id"],
                protected=False,
                eligible_for_action=retention.eligible,
                eligible_at=retention.eligible_at,
                reason=retention.reason,
            )
        if dataset["dataset_id"] in ctx.latest_dataset_ids:
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.ACTIVE_REFERENCED,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=None,
                run_id=None,
                upload_token=None,
                dataset_id=dataset["dataset_id"],
                protected=True,
                eligible_for_action=False,
                eligible_at=None,
                reason=f"Latest {dataset['dataset_type']} dataset for active project {proj_id}.",
                skip_reason="Latest active project dataset.",
            )
        retention = evaluate_retention(
            LifecycleClassification.COMPLETED_ARTIFACT,
            reference_time=dataset["created_at"],
            now=now_utc,
            policy=policy,
            is_protected=False,
        )
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.COMPLETED_ARTIFACT,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=None,
            run_id=None,
            upload_token=None,
            dataset_id=dataset["dataset_id"],
            protected=False,
            eligible_for_action=retention.eligible,
            eligible_at=retention.eligible_at,
            reason=retention.reason,
        )

    # 4. Quarantine CSV artifacts (etl_run_source_quality)
    quality = ctx.quality_by_key.get(obj.storage_key)
    if quality is not None:
        if (quality["workspace_id"], quality["project_id"]) != (ws_id, proj_id):
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=quality["job_id"],
                run_id=quality["run_id"],
                upload_token=None,
                dataset_id=None,
                protected=True,
                eligible_for_action=False,
                eligible_at=None,
                reason="Quality artifact ownership does not match storage key.",
                skip_reason="Quality artifact ownership mismatch.",
            )
        if project_row is None or quality["run_status"] is None:
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=quality["job_id"],
                run_id=quality["run_id"],
                upload_token=None,
                dataset_id=None,
                protected=True,
                eligible_for_action=False,
                eligible_at=None,
                reason="Missing project or pipeline run record; refusing to assume artifact is safe.",
                skip_reason="Missing project or run record.",
            )
        if project_row["deleted_at"] is not None:
            retention = evaluate_retention(
                LifecycleClassification.DELETED_PROJECT_OR_RUN_ARTIFACT,
                reference_time=project_row["deleted_at"],
                now=now_utc,
                policy=policy,
                is_protected=False,
            )
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.DELETED_PROJECT_OR_RUN_ARTIFACT,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=quality["job_id"],
                run_id=quality["run_id"],
                upload_token=None,
                dataset_id=None,
                protected=False,
                eligible_for_action=retention.eligible,
                eligible_at=retention.eligible_at,
                reason=retention.reason,
            )
        if quality["run_status"] == "failed":
            retention = evaluate_retention(
                LifecycleClassification.FAILED_JOB_ARTIFACT,
                reference_time=quality["run_finished_at"] or obj_mtime,
                now=now_utc,
                policy=policy,
                is_protected=False,
            )
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.FAILED_JOB_ARTIFACT,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=quality["job_id"],
                run_id=quality["run_id"],
                upload_token=None,
                dataset_id=None,
                protected=False,
                eligible_for_action=retention.eligible,
                eligible_at=retention.eligible_at,
                reason=retention.reason,
            )
        if quality["run_status"] == "completed":
            retention = evaluate_retention(
                LifecycleClassification.COMPLETED_ARTIFACT,
                reference_time=quality["run_finished_at"] or obj_mtime,
                now=now_utc,
                policy=policy,
                is_protected=False,
            )
            return LifecycleCandidate(
                storage_key=obj.storage_key,
                workspace_id=ws_id,
                project_id=proj_id,
                classification=LifecycleClassification.COMPLETED_ARTIFACT,
                size_bytes=obj.size_bytes,
                last_modified=obj_mtime,
                job_id=quality["job_id"],
                run_id=quality["run_id"],
                upload_token=None,
                dataset_id=None,
                protected=False,
                eligible_for_action=retention.eligible,
                eligible_at=retention.eligible_at,
                reason=retention.reason,
            )
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.PROTECTED_ACTIVE_JOB,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=quality["job_id"],
            run_id=quality["run_id"],
            upload_token=None,
            dataset_id=None,
            protected=True,
            eligible_for_action=False,
            eligible_at=None,
            reason=f"Pipeline run {quality['run_id']} is non-terminal ({quality['run_status']}).",
            skip_reason="Non-terminal pipeline run.",
        )

    # 5. Unreferenced object (missing from pending_uploads, datasets, and quality)
    if project_row is None:
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=None,
            run_id=None,
            upload_token=None,
            dataset_id=None,
            protected=True,
            eligible_for_action=False,
            eligible_at=None,
            reason="Project record is missing for unreferenced key; refusing to assume safe cleanup.",
            skip_reason="Missing project record.",
        )

    if project_row["deleted_at"] is not None:
        retention = evaluate_retention(
            LifecycleClassification.DELETED_PROJECT_OR_RUN_ARTIFACT,
            reference_time=project_row["deleted_at"],
            now=now_utc,
            policy=policy,
            is_protected=False,
        )
        return LifecycleCandidate(
            storage_key=obj.storage_key,
            workspace_id=ws_id,
            project_id=proj_id,
            classification=LifecycleClassification.DELETED_PROJECT_OR_RUN_ARTIFACT,
            size_bytes=obj.size_bytes,
            last_modified=obj_mtime,
            job_id=None,
            run_id=None,
            upload_token=None,
            dataset_id=None,
            protected=False,
            eligible_for_action=retention.eligible,
            eligible_at=retention.eligible_at,
            reason=retention.reason,
        )

    retention = evaluate_retention(
        LifecycleClassification.ORPHAN_UNREFERENCED,
        reference_time=obj_mtime,
        now=now_utc,
        policy=policy,
        is_protected=False,
    )
    return LifecycleCandidate(
        storage_key=obj.storage_key,
        workspace_id=ws_id,
        project_id=proj_id,
        classification=LifecycleClassification.ORPHAN_UNREFERENCED,
        size_bytes=obj.size_bytes,
        last_modified=obj_mtime,
        job_id=None,
        run_id=None,
        upload_token=None,
        dataset_id=None,
        protected=False,
        eligible_for_action=retention.eligible,
        eligible_at=retention.eligible_at,
        reason=retention.reason,
    )


def _discover_temp_candidates(
    *,
    engine: Engine,
    temp_dir: Path,
    workspace_id: int | None,
    now_utc: datetime,
    policy: RetentionPolicy,
    remaining_limit: int | None,
) -> tuple[list[LifecycleCandidate], int, bool]:
    if not temp_dir.exists() or not temp_dir.is_dir():
        return [], 0, False

    entries: list[tuple[Path, int | None]] = []
    scanned = 0
    truncated = False
    for child in sorted(temp_dir.iterdir(), key=lambda p: p.name):
        if not child.name.startswith("pipecraft_job_"):
            continue
        if child.is_symlink() or not child.is_dir():
            continue
        if remaining_limit is not None and len(entries) >= remaining_limit:
            truncated = True
            break
        scanned += 1
        match = _TEMP_DIR_RE.match(child.name)
        job_id = int(match.group("job_id")) if match else None
        entries.append((child, job_id))

    if not entries:
        return [], scanned, truncated

    job_ids = sorted({jid for _, jid in entries if jid is not None})
    jobs_by_id: dict[int, dict[str, Any]] = {}
    active_locks: set[int] = set()
    try:
        with engine.connect() as conn:
            if job_ids:
                for row in conn.execute(
                    select(
                        etl_jobs_table.c.job_id,
                        etl_jobs_table.c.workspace_id,
                        etl_jobs_table.c.project_id,
                        etl_jobs_table.c.run_id,
                        etl_jobs_table.c.status,
                        etl_jobs_table.c.attempt_count,
                        etl_jobs_table.c.max_attempts,
                        etl_jobs_table.c.finished_at,
                    ).where(etl_jobs_table.c.job_id.in_(job_ids))
                ):
                    jobs_by_id[int(row.job_id)] = {
                        "workspace_id": int(row.workspace_id),
                        "project_id": int(row.project_id),
                        "run_id": int(row.run_id) if row.run_id is not None else None,
                        "status": str(row.status),
                        "attempt_count": int(row.attempt_count),
                        "max_attempts": int(row.max_attempts),
                        "finished_at": normalize_utc(row.finished_at),
                    }
                proj_ids = sorted({j["project_id"] for j in jobs_by_id.values()})
                if proj_ids:
                    for row in conn.execute(select_project_locks_stmt(proj_ids, now_utc)):
                        active_locks.add(int(row[0]))
    except SQLAlchemyError as exc:
        raise DiscoveryDatabaseError(
            f"Database query failed during temp directory discovery: {exc}"
        ) from exc

    results: list[LifecycleCandidate] = []
    for path, jid in entries:
        try:
            dir_mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        except OSError:
            dir_mtime = None

        if jid is None or jid not in jobs_by_id:
            if workspace_id is not None:
                continue
            results.append(
                LifecycleCandidate(
                    storage_key=f"temp://{path.name}",
                    workspace_id=None,
                    project_id=None,
                    classification=LifecycleClassification.UNKNOWN_OWNERSHIP,
                    size_bytes=None,
                    last_modified=dir_mtime,
                    job_id=jid,
                    run_id=None,
                    upload_token=None,
                    dataset_id=None,
                    protected=True,
                    eligible_for_action=False,
                    eligible_at=None,
                    reason="Temp directory job_id missing or unparseable in platform.etl_jobs.",
                    skip_reason="Missing or unparseable job record.",
                )
            )
            continue

        job = jobs_by_id[jid]
        if workspace_id is not None and job["workspace_id"] != workspace_id:
            continue

        is_active = (
            job["status"] in _ACTIVE_JOB_STATUSES
            or (job["status"] != "completed" and job["attempt_count"] < job["max_attempts"])
            or job["project_id"] in active_locks
        )
        if is_active:
            results.append(
                LifecycleCandidate(
                    storage_key=f"temp://{path.name}",
                    workspace_id=job["workspace_id"],
                    project_id=job["project_id"],
                    classification=LifecycleClassification.PROTECTED_ACTIVE_JOB,
                    size_bytes=None,
                    last_modified=dir_mtime,
                    job_id=jid,
                    run_id=job["run_id"],
                    upload_token=None,
                    dataset_id=None,
                    protected=True,
                    eligible_for_action=False,
                    eligible_at=None,
                    reason=f"Temp directory belongs to active/retryable/locked job {jid}.",
                    skip_reason="Protected by active job or lock.",
                )
            )
            continue

        retention = evaluate_retention(
            LifecycleClassification.ABANDONED_TEMP_ARTIFACT,
            reference_time=job["finished_at"] or dir_mtime,
            now=now_utc,
            policy=policy,
            is_protected=False,
        )
        results.append(
            LifecycleCandidate(
                storage_key=f"temp://{path.name}",
                workspace_id=job["workspace_id"],
                project_id=job["project_id"],
                classification=LifecycleClassification.ABANDONED_TEMP_ARTIFACT,
                size_bytes=None,
                last_modified=dir_mtime,
                job_id=jid,
                run_id=job["run_id"],
                upload_token=None,
                dataset_id=None,
                protected=False,
                eligible_for_action=retention.eligible,
                eligible_at=retention.eligible_at,
                reason=retention.reason,
            )
        )
    return results, scanned, truncated


class LifecycleDiscoveryService:
    """Read-only storage lifecycle candidate discovery service (zero mutations)."""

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
        self._temp_dir = temp_dir if temp_dir is not None else Path(tempfile.gettempdir())

    def discover(
        self,
        *,
        workspace_id: int | None = None,
        page_size: int = 100,
        batch_size: int = 100,
        max_candidates: int | None = None,
        include_quarantined: bool = False,
        include_temp_dirs: bool = True,
        acquire_advisory_lock: bool = True,
        now: datetime | None = None,
    ) -> DiscoveryReport:
        """Discover and classify lifecycle candidates without mutating storage or DB."""
        if page_size < 1:
            raise ValueError("page_size must be at least 1.")
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")
        if max_candidates is not None and max_candidates < 1:
            raise ValueError("max_candidates must be at least 1.")
        if workspace_id is not None and workspace_id < 1:
            raise ValueError("workspace_id must be at least 1.")

        now_utc = normalize_utc(now) or datetime.now(timezone.utc)

        if acquire_advisory_lock:
            with CleanupAdvisoryLock(self._engine):
                return self._discover_unlocked(
                    workspace_id=workspace_id,
                    page_size=page_size,
                    batch_size=batch_size,
                    max_candidates=max_candidates,
                    include_quarantined=include_quarantined,
                    include_temp_dirs=include_temp_dirs,
                    now_utc=now_utc,
                )
        return self._discover_unlocked(
            workspace_id=workspace_id,
            page_size=page_size,
            batch_size=batch_size,
            max_candidates=max_candidates,
            include_quarantined=include_quarantined,
            include_temp_dirs=include_temp_dirs,
            now_utc=now_utc,
        )

    def _discover_unlocked(
        self,
        *,
        workspace_id: int | None,
        page_size: int,
        batch_size: int,
        max_candidates: int | None,
        include_quarantined: bool,
        include_temp_dirs: bool,
        now_utc: datetime,
    ) -> DiscoveryReport:
        prefixes: list[str] = (
            [f"workspaces/{workspace_id}/"] if workspace_id is not None else [""]
        )
        if include_quarantined and workspace_id is not None:
            prefixes.append(f"{_QUARANTINE_PREFIX}workspaces/{workspace_id}/")

        candidates: list[LifecycleCandidate] = []
        seen_keys: set[str] = set()
        total_scanned = 0
        truncated = False

        batch: list[StoredObjectSummary] = []

        def _flush_batch() -> None:
            if not batch:
                return
            managed_batch: list[StoredObjectSummary] = []
            quarantined_batch: list[StoredObjectSummary] = []
            for item in batch:
                if item.storage_key.startswith(_QUARANTINE_PREFIX):
                    quarantined_batch.append(item)
                else:
                    managed_batch.append(item)

            for q_item in quarantined_batch:
                if include_quarantined:
                    candidates.append(
                        _classify_quarantined_object(
                            q_item,
                            storage=self._storage,
                            now_utc=now_utc,
                            policy=self._policy,
                        )
                    )

            if managed_batch:
                keys = [item.storage_key for item in managed_batch]
                proj_ids: set[int] = set()
                for item in managed_batch:
                    parsed = parse_managed_storage_key(item.storage_key)
                    if parsed is not None:
                        proj_ids.add(parsed[1])
                try:
                    with self._engine.connect() as conn:
                        ctx = _load_batch_db_context(
                            conn,
                            storage_keys=keys,
                            project_ids=proj_ids,
                            now_utc=now_utc,
                        )
                except SQLAlchemyError as exc:
                    raise DiscoveryDatabaseError(
                        f"Database query failed during storage lifecycle discovery: {exc}"
                    ) from exc

                for item in managed_batch:
                    candidates.append(
                        _classify_managed_object(
                            item,
                            ctx=ctx,
                            now_utc=now_utc,
                            policy=self._policy,
                        )
                    )
            batch.clear()

        for prefix in prefixes:
            for obj in self._storage.iter_objects(prefix, page_size=page_size):
                if obj.storage_key.endswith(_LIFECYCLE_SIDECAR_SUFFIX):
                    continue
                if obj.storage_key in seen_keys:
                    continue
                if max_candidates is not None and len(candidates) + len(batch) >= max_candidates:
                    truncated = True
                    break
                seen_keys.add(obj.storage_key)
                total_scanned += 1
                batch.append(obj)
                if len(batch) >= batch_size:
                    _flush_batch()
            _flush_batch()
            if truncated:
                break

        if include_temp_dirs and not truncated:
            remaining = (
                max_candidates - len(candidates) if max_candidates is not None else None
            )
            temp_candidates, temp_scanned, temp_truncated = _discover_temp_candidates(
                engine=self._engine,
                temp_dir=self._temp_dir,
                workspace_id=workspace_id,
                now_utc=now_utc,
                policy=self._policy,
                remaining_limit=remaining,
            )
            candidates.extend(temp_candidates)
            total_scanned += temp_scanned
            truncated = truncated or temp_truncated

        counts = Counter(c.classification.value for c in candidates)
        protected_count = sum(1 for c in candidates if c.protected)
        eligible_count = sum(1 for c in candidates if c.eligible_for_action)
        skipped_count = sum(1 for c in candidates if c.skip_reason is not None)

        return DiscoveryReport(
            candidates=tuple(candidates),
            total_scanned=total_scanned,
            protected_count=protected_count,
            eligible_count=eligible_count,
            skipped_count=skipped_count,
            counts_by_classification=dict(sorted(counts.items())),
            truncated=truncated,
        )
