"""Platform repository abstraction for users, workspaces, projects, and datasets.

NOTE ON PHASE 2B DATABASE DEPENDENCY:
Phase 2A strictly prohibits executing database migrations or creating PostgreSQL
objects. `InMemoryPlatformRepository` powers local development and API tests
until Phase 2B applies `03_platform_and_workspace_isolation.sql` and activates
`SqlAlchemyPlatformRepository`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Protocol

from backend.app.schemas.datasets import ColumnProfile, DatasetStatus, DatasetType
from backend.app.schemas.projects import JobStatus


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
        self, workspace_id: int, project_id: int, upload_token: str, size_bytes: int
    ) -> bool: ...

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


class InMemoryPlatformRepository:
    """Thread-safe in-memory repository used before Phase 2B platform.* DDL migration."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._next_user_id = 1
        self._next_workspace_id = 2  # reserve 1 for CLI default workspace
        self._next_project_id = 2  # reserve 1 for CLI default project
        self._next_dataset_id = 1
        self._users: dict[int, UserRecord] = {}
        self._projects: dict[int, ProjectRecord] = {}
        self._pending_uploads: dict[str, PendingUploadRecord] = {}
        self._datasets: dict[int, DatasetRecord] = {}
        self._audit_logs: list[dict[str, Any]] = []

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
        self, workspace_id: int, project_id: int, upload_token: str, size_bytes: int
    ) -> bool:
        with self._lock:
            pending = self._pending_uploads.get(upload_token)
            if (
                pending is None
                or pending.workspace_id != workspace_id
                or pending.project_id != project_id
            ):
                return False
            pending.uploaded_size_bytes = size_bytes
            return True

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


from backend.app.repositories.sqlalchemy_platform_repo import (  # noqa: E402, F401
    SqlAlchemyPlatformRepository,
)


def empty_project_last_run() -> tuple[JobStatus | None, datetime | None]:
    """Phase 2A helper until Phase 3 connects platform.etl_jobs."""
    return None, None
