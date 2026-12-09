"""SQLAlchemy 2.x PostgreSQL implementation of PlatformRepository targeting `platform.*`."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from backend.app.repositories.platform_repo import (
    DatasetRecord,
    PendingUploadRecord,
    ProjectRecord,
    UserRecord,
)
from backend.app.schemas.datasets import ColumnProfile, DatasetStatus

_platform_meta = MetaData(schema="platform")

users_table = Table(
    "users",
    _platform_meta,
    Column("user_id", BigInteger, primary_key=True, autoincrement=True),
    Column("email", String(255), nullable=False, unique=True),
    Column("password_hash", Text, nullable=False),
    Column("full_name", String(120), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

workspaces_table = Table(
    "workspaces",
    _platform_meta,
    Column("workspace_id", BigInteger, primary_key=True, autoincrement=True),
    Column("name", String(120), nullable=False),
    Column("owner_user_id", BigInteger),
    Column("is_cli_default", Boolean, nullable=False, default=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

projects_table = Table(
    "projects",
    _platform_meta,
    Column("project_id", BigInteger, primary_key=True, autoincrement=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("name", String(100), nullable=False),
    Column("description", String(300)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("deleted_at", DateTime(timezone=True)),
)

pending_uploads_table = Table(
    "pending_uploads",
    _platform_meta,
    Column("upload_token", String(64), primary_key=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("dataset_type", String(32), nullable=False),
    Column("original_filename", String(255), nullable=False),
    Column("storage_key", Text, nullable=False),
    Column("declared_size_bytes", BigInteger, nullable=False),
    Column("uploaded_size_bytes", BigInteger),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

datasets_table = Table(
    "datasets",
    _platform_meta,
    Column("dataset_id", BigInteger, primary_key=True, autoincrement=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("dataset_type", String(32), nullable=False),
    Column("original_filename", String(255), nullable=False),
    Column("storage_key", Text, nullable=False),
    Column("file_size_bytes", BigInteger, nullable=False),
    Column("row_count", Integer, nullable=False),
    Column("status", String(32), nullable=False),
    Column("detected_columns_json", JSONB, nullable=False),
    Column("duplicate_columns_json", JSONB, nullable=False),
    Column("sample_records_json", JSONB, nullable=False),
    Column("suggested_mapping_json", JSONB, nullable=False),
    Column("column_mapping_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

audit_logs_table = Table(
    "audit_logs",
    _platform_meta,
    Column("audit_id", BigInteger, primary_key=True, autoincrement=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("user_id", BigInteger),
    Column("action", String(100), nullable=False),
    Column("resource_type", String(64), nullable=False),
    Column("resource_id", String(64)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


def _row_to_dataset(row: Any) -> DatasetRecord:
    return DatasetRecord(
        dataset_id=int(row.dataset_id),
        workspace_id=int(row.workspace_id),
        project_id=int(row.project_id),
        dataset_type=row.dataset_type,
        original_filename=row.original_filename,
        storage_key=row.storage_key,
        file_size_bytes=int(row.file_size_bytes),
        row_count=int(row.row_count),
        status=row.status,
        detected_columns=[ColumnProfile(**col) for col in (row.detected_columns_json or [])],
        duplicate_columns=list(row.duplicate_columns_json or []),
        sample_records=list(row.sample_records_json or []),
        suggested_mapping=dict(row.suggested_mapping_json or {}),
        column_mapping=dict(row.column_mapping_json or {}),
        created_at=row.created_at,
    )


class SqlAlchemyPlatformRepository:
    """PostgreSQL-backed PlatformRepository using explicit short-lived transactions."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def verify_schema_ready(self) -> None:
        """Read-only startup check verifying DB connectivity and `platform` tables."""
        with self._engine.connect() as conn:
            ready = conn.execute(
                text(
                    "SELECT to_regclass('platform.users') IS NOT NULL "
                    "AND to_regclass('platform.projects') IS NOT NULL;"
                )
            ).scalar_one()
        if ready is not True:
            raise RuntimeError(
                "PostgreSQL platform schema is not initialized. "
                "Apply sql/ddl/03_platform_and_workspace_isolation.sql first."
            )

    def create_user_and_workspace(
        self,
        email: str,
        password_hash: str,
        full_name: str,
        workspace_name: str | None,
    ) -> UserRecord:
        norm_email = email.strip().lower()
        clean_name = full_name.strip()
        ws_name = workspace_name.strip() if workspace_name else f"{clean_name}'s Workspace"

        try:
            with self._engine.begin() as conn:
                user_row = conn.execute(
                    insert(users_table)
                    .values(
                        email=norm_email,
                        password_hash=password_hash,
                        full_name=clean_name,
                    )
                    .returning(users_table.c.user_id, users_table.c.created_at)
                ).one()

                ws_id = int(
                    conn.execute(
                        insert(workspaces_table)
                        .values(
                            name=ws_name,
                            owner_user_id=int(user_row.user_id),
                            is_cli_default=False,
                        )
                        .returning(workspaces_table.c.workspace_id)
                    ).scalar_one()
                )
        except IntegrityError as exc:
            raise ValueError("An account with this email already exists.") from exc

        return UserRecord(
            user_id=int(user_row.user_id),
            email=norm_email,
            password_hash=password_hash,
            full_name=clean_name,
            workspace_id=ws_id,
            workspace_name=ws_name,
            created_at=user_row.created_at,
        )

    def get_user_by_email(self, email: str) -> UserRecord | None:
        norm_email = email.strip().lower()
        stmt = (
            select(
                users_table.c.user_id,
                users_table.c.email,
                users_table.c.password_hash,
                users_table.c.full_name,
                users_table.c.created_at,
                workspaces_table.c.workspace_id,
                workspaces_table.c.name.label("workspace_name"),
            )
            .join(
                workspaces_table,
                workspaces_table.c.owner_user_id == users_table.c.user_id,
            )
            .where(users_table.c.email == norm_email)
            .order_by(workspaces_table.c.workspace_id.asc())
            .limit(1)
        )
        with self._engine.connect() as conn:
            row = conn.execute(stmt).fetchone()
        if row is None:
            return None
        return UserRecord(
            user_id=int(row.user_id),
            email=row.email,
            password_hash=row.password_hash,
            full_name=row.full_name,
            workspace_id=int(row.workspace_id),
            workspace_name=row.workspace_name,
            created_at=row.created_at,
        )

    def get_user_by_id(self, user_id: int) -> UserRecord | None:
        stmt = (
            select(
                users_table.c.user_id,
                users_table.c.email,
                users_table.c.password_hash,
                users_table.c.full_name,
                users_table.c.created_at,
                workspaces_table.c.workspace_id,
                workspaces_table.c.name.label("workspace_name"),
            )
            .join(
                workspaces_table,
                workspaces_table.c.owner_user_id == users_table.c.user_id,
            )
            .where(users_table.c.user_id == user_id)
            .order_by(workspaces_table.c.workspace_id.asc())
            .limit(1)
        )
        with self._engine.connect() as conn:
            row = conn.execute(stmt).fetchone()
        if row is None:
            return None
        return UserRecord(
            user_id=int(row.user_id),
            email=row.email,
            password_hash=row.password_hash,
            full_name=row.full_name,
            workspace_id=int(row.workspace_id),
            workspace_name=row.workspace_name,
            created_at=row.created_at,
        )

    def list_projects(self, workspace_id: int) -> list[ProjectRecord]:
        stmt = (
            select(projects_table)
            .where(
                projects_table.c.workspace_id == workspace_id,
                projects_table.c.deleted_at.is_(None),
            )
            .order_by(projects_table.c.created_at.desc(), projects_table.c.project_id.desc())
        )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [
            ProjectRecord(
                project_id=int(r.project_id),
                workspace_id=int(r.workspace_id),
                name=r.name,
                description=r.description,
                created_at=r.created_at,
                deleted_at=r.deleted_at,
            )
            for r in rows
        ]

    def get_project(self, workspace_id: int, project_id: int) -> ProjectRecord | None:
        stmt = select(projects_table).where(
            projects_table.c.workspace_id == workspace_id,
            projects_table.c.project_id == project_id,
            projects_table.c.deleted_at.is_(None),
        )
        with self._engine.connect() as conn:
            r = conn.execute(stmt).fetchone()
        if r is None:
            return None
        return ProjectRecord(
            project_id=int(r.project_id),
            workspace_id=int(r.workspace_id),
            name=r.name,
            description=r.description,
            created_at=r.created_at,
            deleted_at=r.deleted_at,
        )

    def create_project(
        self, workspace_id: int, name: str, description: str | None
    ) -> ProjectRecord:
        stmt = (
            insert(projects_table)
            .values(
                workspace_id=workspace_id,
                name=name.strip(),
                description=description.strip() if description else None,
            )
            .returning(projects_table)
        )
        with self._engine.begin() as conn:
            r = conn.execute(stmt).one()
        return ProjectRecord(
            project_id=int(r.project_id),
            workspace_id=int(r.workspace_id),
            name=r.name,
            description=r.description,
            created_at=r.created_at,
            deleted_at=r.deleted_at,
        )

    def soft_delete_project(self, workspace_id: int, project_id: int) -> bool:
        stmt = (
            update(projects_table)
            .where(
                projects_table.c.workspace_id == workspace_id,
                projects_table.c.project_id == project_id,
                projects_table.c.deleted_at.is_(None),
            )
            .values(deleted_at=datetime.now(timezone.utc))
        )
        with self._engine.begin() as conn:
            res = conn.execute(stmt)
        return res.rowcount > 0

    def count_datasets(self, workspace_id: int, project_id: int) -> int:
        stmt = select(func.count()).select_from(datasets_table).where(
            datasets_table.c.workspace_id == workspace_id,
            datasets_table.c.project_id == project_id,
        )
        with self._engine.connect() as conn:
            return int(conn.execute(stmt).scalar_one())

    def create_pending_upload(self, record: PendingUploadRecord) -> PendingUploadRecord:
        stmt = insert(pending_uploads_table).values(
            upload_token=record.upload_token,
            workspace_id=record.workspace_id,
            project_id=record.project_id,
            dataset_type=record.dataset_type,
            original_filename=record.original_filename,
            storage_key=record.storage_key,
            declared_size_bytes=record.declared_size_bytes,
            uploaded_size_bytes=record.uploaded_size_bytes,
            expires_at=record.expires_at,
        )
        with self._engine.begin() as conn:
            conn.execute(stmt)
        return record

    def get_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> PendingUploadRecord | None:
        stmt = select(pending_uploads_table).where(
            pending_uploads_table.c.workspace_id == workspace_id,
            pending_uploads_table.c.project_id == project_id,
            pending_uploads_table.c.upload_token == upload_token,
        )
        with self._engine.connect() as conn:
            r = conn.execute(stmt).fetchone()
        if r is None:
            return None
        return PendingUploadRecord(
            upload_token=r.upload_token,
            workspace_id=int(r.workspace_id),
            project_id=int(r.project_id),
            dataset_type=r.dataset_type,
            original_filename=r.original_filename,
            storage_key=r.storage_key,
            declared_size_bytes=int(r.declared_size_bytes),
            expires_at=r.expires_at,
            uploaded_size_bytes=int(r.uploaded_size_bytes)
            if r.uploaded_size_bytes is not None
            else None,
        )

    def mark_upload_received(
        self, workspace_id: int, project_id: int, upload_token: str, size_bytes: int
    ) -> bool:
        stmt = (
            update(pending_uploads_table)
            .where(
                pending_uploads_table.c.workspace_id == workspace_id,
                pending_uploads_table.c.project_id == project_id,
                pending_uploads_table.c.upload_token == upload_token,
            )
            .values(uploaded_size_bytes=size_bytes)
        )
        with self._engine.begin() as conn:
            res = conn.execute(stmt)
        return res.rowcount > 0

    def create_dataset(self, record: DatasetRecord) -> DatasetRecord:
        stmt = (
            insert(datasets_table)
            .values(
                workspace_id=record.workspace_id,
                project_id=record.project_id,
                dataset_type=record.dataset_type,
                original_filename=record.original_filename,
                storage_key=record.storage_key,
                file_size_bytes=record.file_size_bytes,
                row_count=record.row_count,
                status=record.status,
                detected_columns_json=[c.model_dump() for c in record.detected_columns],
                duplicate_columns_json=list(record.duplicate_columns),
                sample_records_json=list(record.sample_records),
                suggested_mapping_json=dict(record.suggested_mapping),
                column_mapping_json=dict(record.column_mapping),
            )
            .returning(datasets_table)
        )
        with self._engine.begin() as conn:
            r = conn.execute(stmt).one()
        return _row_to_dataset(r)

    def list_datasets(self, workspace_id: int, project_id: int) -> list[DatasetRecord]:
        stmt = (
            select(datasets_table)
            .where(
                datasets_table.c.workspace_id == workspace_id,
                datasets_table.c.project_id == project_id,
            )
            .order_by(datasets_table.c.created_at.desc(), datasets_table.c.dataset_id.desc())
        )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [_row_to_dataset(r) for r in rows]

    def get_dataset(
        self, workspace_id: int, project_id: int, dataset_id: int
    ) -> DatasetRecord | None:
        stmt = select(datasets_table).where(
            datasets_table.c.workspace_id == workspace_id,
            datasets_table.c.project_id == project_id,
            datasets_table.c.dataset_id == dataset_id,
        )
        with self._engine.connect() as conn:
            r = conn.execute(stmt).fetchone()
        return _row_to_dataset(r) if r is not None else None

    def update_dataset_mapping(
        self,
        workspace_id: int,
        project_id: int,
        dataset_id: int,
        mapping: dict[str, str],
        status: DatasetStatus,
    ) -> DatasetRecord | None:
        stmt = (
            update(datasets_table)
            .where(
                datasets_table.c.workspace_id == workspace_id,
                datasets_table.c.project_id == project_id,
                datasets_table.c.dataset_id == dataset_id,
            )
            .values(column_mapping_json=dict(mapping), status=status)
            .returning(datasets_table)
        )
        with self._engine.begin() as conn:
            r = conn.execute(stmt).fetchone()
        return _row_to_dataset(r) if r is not None else None

    def record_audit_log(
        self,
        workspace_id: int,
        user_id: int | None,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
    ) -> None:
        stmt = insert(audit_logs_table).values(
            workspace_id=workspace_id,
            user_id=user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
        )
        with self._engine.begin() as conn:
            conn.execute(stmt)
