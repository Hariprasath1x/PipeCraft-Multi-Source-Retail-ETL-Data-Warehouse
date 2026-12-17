"""Platform repository abstraction for users, workspaces, projects, and datasets.

NOTE ON PHASE 2B DATABASE DEPENDENCY:
Phase 2A strictly prohibits executing database migrations or creating PostgreSQL
objects. `InMemoryPlatformRepository` powers local development and API tests
until Phase 2B applies `03_platform_and_workspace_isolation.sql` and activates
`SqlAlchemyPlatformRepository`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from threading import Lock
from typing import Any, Protocol

from backend.app.schemas.datasets import ColumnProfile, DatasetStatus, DatasetType
from backend.app.schemas.projects import JobStatus


ACTIVE_JOB_STATUSES: tuple[str, ...] = (
    "queued",
    "validating",
    "extracting",
    "transforming",
    "loading",
)


class ActiveJobExistsError(ValueError):
    """Raised when an active ETL job already exists for a project."""


class UploadTokenConsumedError(ValueError):
    """Raised when a pending upload token was already consumed or does not exist."""


class UploadTokenExpiredError(ValueError):
    """Raised when a pending upload token has expired."""


class UploadAlreadyReceivedError(ValueError):
    """Raised when a pending upload token has already received a file."""


class UploadInProgressError(ValueError):
    """Raised when another upload request is currently in progress for a token."""


class WarehouseUnavailableError(RuntimeError):
    """Raised when warehouse exploration is requested without PostgreSQL persistence."""


class QualityUnavailableError(RuntimeError):
    """Raised when data quality inspection is requested without PostgreSQL persistence."""


class AnalyticsUnavailableError(RuntimeError):
    """Raised when analytics queries are requested without PostgreSQL persistence."""


@dataclass
class WarehousePage:
    items: list[Any]
    total: int
    page: int
    page_size: int
    total_pages: int


@dataclass
class JobRecord:
    job_id: int
    workspace_id: int
    project_id: int
    run_id: int | None
    execution_mode: str
    status: JobStatus
    current_stage: str
    records_processed: int
    records_accepted: int
    records_rejected: int
    error_message: str | None
    attempt_count: int
    max_attempts: int
    worker_heartbeat_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    claim_token: str | None = None
    claim_generation: int = 0
    dataset_scope: str = "all"


@dataclass
class DashboardRunItem:
    run_id: int
    run_code: str
    project_id: int
    project_name: str
    execution_mode: str
    status: JobStatus
    current_stage: str | None
    records_processed: int
    records_accepted: int
    records_rejected: int
    started_at: datetime
    finished_at: datetime | None
    error_message: str | None


@dataclass
class DashboardSummaryData:
    total_runs: int
    successful_runs: int
    failed_runs: int
    total_records_processed: int
    total_records_rejected: int
    latest_status: JobStatus | None
    recent_runs: list[DashboardRunItem]


@dataclass
class UserRecord:
    user_id: int
    email: str
    password_hash: str
    full_name: str
    workspace_id: int
    workspace_name: str
    created_at: datetime


@dataclass
class ProjectRecord:
    project_id: int
    workspace_id: int
    name: str
    description: str | None
    created_at: datetime
    deleted_at: datetime | None = None


@dataclass
class PendingUploadRecord:
    upload_token: str
    workspace_id: int
    project_id: int
    dataset_type: DatasetType
    original_filename: str
    storage_key: str
    declared_size_bytes: int
    expires_at: datetime
    uploaded_size_bytes: int | None = None


@dataclass
class DatasetRecord:
    dataset_id: int
    workspace_id: int
    project_id: int
    dataset_type: DatasetType
    original_filename: str
    storage_key: str
    file_size_bytes: int
    row_count: int
    status: DatasetStatus
    detected_columns: list[ColumnProfile]
    duplicate_columns: list[str]
    sample_records: list[dict[str, Any]]
    suggested_mapping: dict[str, str]
    column_mapping: dict[str, str] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class PlatformRepository(Protocol):
    """Repository interface for Phase 2A platform entities."""

    def verify_schema_ready(self) -> None: ...

    def create_user_and_workspace(
        self, email: str, password_hash: str, full_name: str, workspace_name: str | None
    ) -> UserRecord: ...

    def get_user_by_email(self, email: str) -> UserRecord | None: ...

    def get_user_by_id(self, user_id: int) -> UserRecord | None: ...

    def list_projects(self, workspace_id: int) -> list[ProjectRecord]: ...

    def get_project(self, workspace_id: int, project_id: int) -> ProjectRecord | None: ...

    def create_project(
        self, workspace_id: int, name: str, description: str | None
    ) -> ProjectRecord: ...

    def soft_delete_project(self, workspace_id: int, project_id: int) -> bool: ...

    def count_datasets(self, workspace_id: int, project_id: int) -> int: ...

    def create_pending_upload(self, record: PendingUploadRecord) -> PendingUploadRecord: ...

    def get_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> PendingUploadRecord | None: ...

    def mark_upload_received(
        self,
        workspace_id: int,
        project_id: int,
        upload_token: str,
        size_bytes: int,
        *,
        require_reserved: bool = False,
    ) -> bool: ...

    def reserve_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> PendingUploadRecord: ...

    def release_upload_reservation(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> bool: ...

    def delete_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> bool: ...

    def consume_pending_upload_and_create_dataset(
        self,
        workspace_id: int,
        project_id: int,
        upload_token: str,
        record: DatasetRecord,
        user_id: int | None = None,
    ) -> DatasetRecord: ...

    def create_dataset(self, record: DatasetRecord) -> DatasetRecord: ...

    def list_datasets(self, workspace_id: int, project_id: int) -> list[DatasetRecord]: ...

    def get_dataset(
        self, workspace_id: int, project_id: int, dataset_id: int
    ) -> DatasetRecord | None: ...

    def update_dataset_mapping(
        self,
        workspace_id: int,
        project_id: int,
        dataset_id: int,
        mapping: dict[str, str],
        status: DatasetStatus,
    ) -> DatasetRecord | None: ...

    def record_audit_log(
        self,
        workspace_id: int,
        user_id: int | None,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
    ) -> None: ...

    def create_job(
        self,
        workspace_id: int,
        project_id: int,
        execution_mode: str,
        max_attempts: int = 3,
        dataset_scope: str = "all",
    ) -> JobRecord: ...

    def list_jobs(
        self, workspace_id: int, project_id: int, limit: int = 50
    ) -> list[JobRecord]: ...

    def get_job(
        self, workspace_id: int, project_id: int, job_id: int
    ) -> JobRecord | None: ...

    def get_project_last_job(
        self, workspace_id: int, project_id: int
    ) -> JobRecord | None: ...

    def get_dashboard_summary(
        self, workspace_id: int, limit_runs: int = 10
    ) -> DashboardSummaryData: ...

    def list_warehouse_products(
        self,
        workspace_id: int,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 25,
        search: str | None = None,
        category: str | None = None,
        sort_by: str = "product_id",
        sort_dir: str = "asc",
    ) -> WarehousePage: ...

    def list_warehouse_customers(
        self,
        workspace_id: int,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 25,
        search: str | None = None,
        segment: str | None = None,
        country: str | None = None,
        sort_by: str = "customer_id",
        sort_dir: str = "asc",
    ) -> WarehousePage: ...

    def list_warehouse_sales(
        self,
        workspace_id: int,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 25,
        order_id: str | None = None,
        order_status: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        sort_by: str = "order_date",
        sort_dir: str = "desc",
    ) -> WarehousePage: ...

    def list_quality_runs(
        self, workspace_id: int, project_id: int, limit: int = 20
    ) -> list[Any]: ...

    def get_quality_run(
        self, workspace_id: int, project_id: int, run_id: int
    ) -> Any | None: ...

    def list_rejected_records(
        self,
        workspace_id: int,
        project_id: int,
        run_id: int,
        *,
        source_name: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> WarehousePage: ...

    def get_quarantine_artifact_key(
        self, workspace_id: int, project_id: int, run_id: int, source_name: str
    ) -> str | None: ...

    def get_project_analytics(
        self,
        workspace_id: int,
        project_id: int,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        order_status: str | None = None,
        top_limit: int = 10,
    ) -> Any: ...


class InMemoryPlatformRepository:
    """Thread-safe in-memory repository used before Phase 2B platform.* DDL migration."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._next_user_id = 1
        self._next_workspace_id = 2  # reserve 1 for CLI default workspace
        self._next_project_id = 2  # reserve 1 for CLI default project
        self._next_dataset_id = 1
        self._next_job_id = 1
        self._users: dict[int, UserRecord] = {}
        self._projects: dict[int, ProjectRecord] = {}
        self._pending_uploads: dict[str, PendingUploadRecord] = {}
        self._datasets: dict[int, DatasetRecord] = {}
        self._jobs: dict[int, JobRecord] = {}
        self._audit_logs: list[dict[str, Any]] = []

    def verify_schema_ready(self) -> None:
        return None

    def create_user_and_workspace(
        self,
        email: str,
        password_hash: str,
        full_name: str,
        workspace_name: str | None,
    ) -> UserRecord:
        norm_email = email.strip().lower()
        with self._lock:
            if any(u.email == norm_email for u in self._users.values()):
                raise ValueError("An account with this email already exists.")
            user_id = self._next_user_id
            ws_id = self._next_workspace_id
            self._next_user_id += 1
            self._next_workspace_id += 1
            user = UserRecord(
                user_id=user_id,
                email=norm_email,
                password_hash=password_hash,
                full_name=full_name.strip(),
                workspace_id=ws_id,
                workspace_name=(workspace_name or f"{full_name.strip()}'s Workspace"),
                created_at=datetime.now(timezone.utc),
            )
            self._users[user_id] = user
            return user

    def get_user_by_email(self, email: str) -> UserRecord | None:
        norm_email = email.strip().lower()
        with self._lock:
            return next((u for u in self._users.values() if u.email == norm_email), None)

    def get_user_by_id(self, user_id: int) -> UserRecord | None:
        with self._lock:
            return self._users.get(user_id)

    def list_projects(self, workspace_id: int) -> list[ProjectRecord]:
        with self._lock:
            return sorted(
                [
                    p
                    for p in self._projects.values()
                    if p.workspace_id == workspace_id and p.deleted_at is None
                ],
                key=lambda p: p.created_at,
                reverse=True,
            )

    def get_project(self, workspace_id: int, project_id: int) -> ProjectRecord | None:
        with self._lock:
            proj = self._projects.get(project_id)
            if not proj or proj.workspace_id != workspace_id or proj.deleted_at is not None:
                return None
            return proj

    def create_project(
        self, workspace_id: int, name: str, description: str | None
    ) -> ProjectRecord:
        with self._lock:
            pid = self._next_project_id
            self._next_project_id += 1
            proj = ProjectRecord(
                project_id=pid,
                workspace_id=workspace_id,
                name=name.strip(),
                description=description.strip() if description else None,
                created_at=datetime.now(timezone.utc),
            )
            self._projects[pid] = proj
            return proj

    def soft_delete_project(self, workspace_id: int, project_id: int) -> bool:
        with self._lock:
            proj = self._projects.get(project_id)
            if not proj or proj.workspace_id != workspace_id or proj.deleted_at is not None:
                return False
            proj.deleted_at = datetime.now(timezone.utc)
            return True

    def count_datasets(self, workspace_id: int, project_id: int) -> int:
        with self._lock:
            return sum(
                1
                for d in self._datasets.values()
                if d.workspace_id == workspace_id and d.project_id == project_id
            )

    def create_pending_upload(self, record: PendingUploadRecord) -> PendingUploadRecord:
        with self._lock:
            self._pending_uploads[record.upload_token] = record
            return record

    def get_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> PendingUploadRecord | None:
        with self._lock:
            pending = self._pending_uploads.get(upload_token)
            if (
                pending is None
                or pending.workspace_id != workspace_id
                or pending.project_id != project_id
            ):
                return None
            return pending

    def mark_upload_received(
        self,
        workspace_id: int,
        project_id: int,
        upload_token: str,
        size_bytes: int,
        *,
        require_reserved: bool = False,
    ) -> bool:
        with self._lock:
            pending = self._pending_uploads.get(upload_token)
            if (
                pending is None
                or pending.workspace_id != workspace_id
                or pending.project_id != project_id
            ):
                return False
            if require_reserved:
                if pending.uploaded_size_bytes != -1:
                    return False
            elif pending.uploaded_size_bytes is not None and pending.uploaded_size_bytes >= 0:
                return False
            pending.uploaded_size_bytes = size_bytes
            return True

    def reserve_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> PendingUploadRecord:
        with self._lock:
            pending = self._pending_uploads.get(upload_token)
            if (
                pending is None
                or pending.workspace_id != workspace_id
                or pending.project_id != project_id
            ):
                raise UploadTokenConsumedError("Upload token not found.")
            if datetime.now(timezone.utc) > pending.expires_at:
                raise UploadTokenExpiredError("Upload token expired.")
            if pending.uploaded_size_bytes == -1:
                raise UploadInProgressError("Upload is already in progress for this token.")
            if pending.uploaded_size_bytes is not None:
                raise UploadAlreadyReceivedError(
                    "Upload has already been received for this token."
                )
            pending.uploaded_size_bytes = -1
            return pending

    def release_upload_reservation(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> bool:
        with self._lock:
            pending = self._pending_uploads.get(upload_token)
            if (
                pending is None
                or pending.workspace_id != workspace_id
                or pending.project_id != project_id
                or pending.uploaded_size_bytes != -1
            ):
                return False
            pending.uploaded_size_bytes = None
            return True

    def delete_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> bool:
        with self._lock:
            pending = self._pending_uploads.get(upload_token)
            if (
                pending is None
                or pending.workspace_id != workspace_id
                or pending.project_id != project_id
            ):
                return False
            del self._pending_uploads[upload_token]
            return True

    def consume_pending_upload_and_create_dataset(
        self,
        workspace_id: int,
        project_id: int,
        upload_token: str,
        record: DatasetRecord,
        user_id: int | None = None,
    ) -> DatasetRecord:
        with self._lock:
            pending = self._pending_uploads.get(upload_token)
            if (
                pending is None
                or pending.workspace_id != workspace_id
                or pending.project_id != project_id
            ):
                raise UploadTokenConsumedError(
                    "Upload token has already been consumed or does not exist."
                )
            if datetime.now(timezone.utc) > pending.expires_at:
                raise UploadTokenExpiredError("Upload token expired.")
            if pending.uploaded_size_bytes is None or pending.uploaded_size_bytes < 0:
                raise ValueError("Uploaded file has not been received for this token.")

            dataset_id = self._next_dataset_id
            self._next_dataset_id += 1
            stored = DatasetRecord(
                dataset_id=dataset_id,
                workspace_id=record.workspace_id,
                project_id=record.project_id,
                dataset_type=record.dataset_type,
                original_filename=record.original_filename,
                storage_key=record.storage_key,
                file_size_bytes=record.file_size_bytes,
                row_count=record.row_count,
                status=record.status,
                detected_columns=list(record.detected_columns),
                duplicate_columns=list(record.duplicate_columns),
                sample_records=list(record.sample_records),
                suggested_mapping=dict(record.suggested_mapping),
                column_mapping=dict(record.column_mapping),
            )
            self._pending_uploads.pop(upload_token)
            self._datasets[dataset_id] = stored
            self._audit_logs.append(
                {
                    "workspace_id": workspace_id,
                    "user_id": user_id,
                    "action": "dataset.confirmed",
                    "resource_type": "dataset",
                    "resource_id": str(dataset_id),
                    "created_at": datetime.now(timezone.utc),
                }
            )
            return stored

    def create_dataset(self, record: DatasetRecord) -> DatasetRecord:
        with self._lock:
            did = self._next_dataset_id
            self._next_dataset_id += 1
            record.dataset_id = did
            self._datasets[did] = record
            return record

    def list_datasets(self, workspace_id: int, project_id: int) -> list[DatasetRecord]:
        with self._lock:
            return sorted(
                [
                    d
                    for d in self._datasets.values()
                    if d.workspace_id == workspace_id and d.project_id == project_id
                ],
                key=lambda d: d.created_at,
                reverse=True,
            )

    def get_dataset(
        self, workspace_id: int, project_id: int, dataset_id: int
    ) -> DatasetRecord | None:
        with self._lock:
            ds = self._datasets.get(dataset_id)
            if not ds or ds.workspace_id != workspace_id or ds.project_id != project_id:
                return None
            return ds

    def update_dataset_mapping(
        self,
        workspace_id: int,
        project_id: int,
        dataset_id: int,
        mapping: dict[str, str],
        status: DatasetStatus,
    ) -> DatasetRecord | None:
        with self._lock:
            ds = self._datasets.get(dataset_id)
            if not ds or ds.workspace_id != workspace_id or ds.project_id != project_id:
                return None
            ds.column_mapping = dict(mapping)
            ds.status = status
            return ds

    def record_audit_log(
        self,
        workspace_id: int,
        user_id: int | None,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
    ) -> None:
        with self._lock:
            self._audit_logs.append(
                {
                    "workspace_id": workspace_id,
                    "user_id": user_id,
                    "action": action,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "created_at": datetime.now(timezone.utc),
                }
            )

    def create_job(
        self,
        workspace_id: int,
        project_id: int,
        execution_mode: str,
        max_attempts: int = 3,
        dataset_scope: str = "all",
    ) -> JobRecord:
        with self._lock:
            for existing in self._jobs.values():
                if (
                    existing.workspace_id == workspace_id
                    and existing.project_id == project_id
                    and existing.status in ACTIVE_JOB_STATUSES
                ):
                    raise ActiveJobExistsError("An active ETL job already exists for this project.")
            job_id = self._next_job_id
            self._next_job_id += 1
            job = JobRecord(
                job_id=job_id,
                workspace_id=workspace_id,
                project_id=project_id,
                run_id=None,
                execution_mode=execution_mode,
                dataset_scope=dataset_scope,
                status="queued",
                current_stage="queued",
                records_processed=0,
                records_accepted=0,
                records_rejected=0,
                error_message=None,
                attempt_count=0,
                max_attempts=max_attempts,
                worker_heartbeat_at=None,
                started_at=None,
                finished_at=None,
                created_at=datetime.now(timezone.utc),
            )
            self._jobs[job_id] = job
            return job

    def list_jobs(
        self, workspace_id: int, project_id: int, limit: int = 50
    ) -> list[JobRecord]:
        with self._lock:
            jobs = [
                j
                for j in self._jobs.values()
                if j.workspace_id == workspace_id and j.project_id == project_id
            ]
            jobs.sort(key=lambda j: (j.created_at, j.job_id), reverse=True)
            return jobs[:limit]

    def get_job(
        self, workspace_id: int, project_id: int, job_id: int
    ) -> JobRecord | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.workspace_id != workspace_id or job.project_id != project_id:
                return None
            return job

    def get_project_last_job(
        self, workspace_id: int, project_id: int
    ) -> JobRecord | None:
        jobs = self.list_jobs(workspace_id, project_id, limit=1)
        return jobs[0] if jobs else None

    def get_dashboard_summary(
        self, workspace_id: int, limit_runs: int = 10
    ) -> DashboardSummaryData:
        with self._lock:
            ws_jobs = [j for j in self._jobs.values() if j.workspace_id == workspace_id]
            ws_jobs.sort(key=lambda j: (j.created_at, j.job_id), reverse=True)
            successful_runs = sum(1 for j in ws_jobs if j.status == "completed")
            failed_runs = sum(1 for j in ws_jobs if j.status == "failed")
            total_processed = sum(j.records_processed for j in ws_jobs)
            total_rejected = sum(j.records_rejected for j in ws_jobs)
            latest_status: JobStatus | None = ws_jobs[0].status if ws_jobs else None
            recent_runs = []
            for j in ws_jobs[:limit_runs]:
                proj = self._projects.get(j.project_id)
                recent_runs.append(
                    DashboardRunItem(
                        run_id=j.run_id or j.job_id,
                        run_code=f"job-{j.job_id}",
                        project_id=j.project_id,
                        project_name=proj.name if proj else f"Project {j.project_id}",
                        execution_mode=j.execution_mode,
                        status=j.status,
                        current_stage=j.current_stage,
                        records_processed=j.records_processed,
                        records_accepted=j.records_accepted,
                        records_rejected=j.records_rejected,
                        started_at=j.started_at or j.created_at,
                        finished_at=j.finished_at,
                        error_message=j.error_message,
                    )
                )
            return DashboardSummaryData(
                total_runs=len(ws_jobs),
                successful_runs=successful_runs,
                failed_runs=failed_runs,
                total_records_processed=total_processed,
                total_records_rejected=total_rejected,
                latest_status=latest_status,
                recent_runs=recent_runs,
            )

    def list_warehouse_products(
        self,
        workspace_id: int,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 25,
        search: str | None = None,
        category: str | None = None,
        sort_by: str = "product_id",
        sort_dir: str = "asc",
    ) -> WarehousePage:
        raise WarehouseUnavailableError(
            "PostgreSQL platform persistence is required to explore warehouse data."
        )

    def list_quality_runs(
        self, workspace_id: int, project_id: int, limit: int = 20
    ) -> list[Any]:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def get_quality_run(
        self, workspace_id: int, project_id: int, run_id: int
    ) -> Any | None:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def list_rejected_records(
        self,
        workspace_id: int,
        project_id: int,
        run_id: int,
        *,
        source_name: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> WarehousePage:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def get_quarantine_artifact_key(
        self, workspace_id: int, project_id: int, run_id: int, source_name: str
    ) -> str | None:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def list_warehouse_customers(
        self,
        workspace_id: int,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 25,
        search: str | None = None,
        segment: str | None = None,
        country: str | None = None,
        sort_by: str = "customer_id",
        sort_dir: str = "asc",
    ) -> WarehousePage:
        raise WarehouseUnavailableError(
            "PostgreSQL platform persistence is required to explore warehouse data."
        )

    def list_quality_runs(
        self, workspace_id: int, project_id: int, limit: int = 20
    ) -> list[Any]:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def get_quality_run(
        self, workspace_id: int, project_id: int, run_id: int
    ) -> Any | None:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def list_rejected_records(
        self,
        workspace_id: int,
        project_id: int,
        run_id: int,
        *,
        source_name: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> WarehousePage:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def get_quarantine_artifact_key(
        self, workspace_id: int, project_id: int, run_id: int, source_name: str
    ) -> str | None:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def list_warehouse_sales(
        self,
        workspace_id: int,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 25,
        order_id: str | None = None,
        order_status: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        sort_by: str = "order_date",
        sort_dir: str = "desc",
    ) -> WarehousePage:
        raise WarehouseUnavailableError(
            "PostgreSQL platform persistence is required to explore warehouse data."
        )

    def list_quality_runs(
        self, workspace_id: int, project_id: int, limit: int = 20
    ) -> list[Any]:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def get_quality_run(
        self, workspace_id: int, project_id: int, run_id: int
    ) -> Any | None:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def list_rejected_records(
        self,
        workspace_id: int,
        project_id: int,
        run_id: int,
        *,
        source_name: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> WarehousePage:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def get_quarantine_artifact_key(
        self, workspace_id: int, project_id: int, run_id: int, source_name: str
    ) -> str | None:
        raise QualityUnavailableError(
            "PostgreSQL platform persistence is required to inspect data quality."
        )

    def get_project_analytics(
        self,
        workspace_id: int,
        project_id: int,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        order_status: str | None = None,
        top_limit: int = 10,
    ) -> Any:
        raise AnalyticsUnavailableError(
            "PostgreSQL platform persistence is required to view retail analytics."
        )


from backend.app.repositories.sqlalchemy_platform_repo import (  # noqa: E402, F401
    SqlAlchemyPlatformRepository,
)


def empty_project_last_run() -> tuple[JobStatus | None, datetime | None]:
    """Phase 2A helper until Phase 3 connects platform.etl_jobs."""
    return None, None
