"""SQLAlchemy 2.x PostgreSQL implementation of PlatformRepository targeting `platform.*`."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    cast,
    delete,
    func,
    insert,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from backend.app.repositories.platform_repo import (
    ActiveJobExistsError,
    DashboardRunItem,
    DashboardSummaryData,
    DatasetRecord,
    JobRecord,
    PendingUploadRecord,
    ProjectRecord,
    UploadAlreadyReceivedError,
    UploadInProgressError,
    UploadTokenConsumedError,
    UploadTokenExpiredError,
    UserRecord,
    WarehousePage,
)
from backend.app.schemas.analytics import (
    AnalyticsKpis,
    AnalyticsOverviewResponse,
    CategoryPerformanceItem,
    CustomerSegmentItem,
    MonthlyTrendPoint,
    TopProductAnalytics,
)
from backend.app.schemas.datasets import ColumnProfile, DatasetStatus
from backend.app.schemas.projects import JobStatus
from backend.app.schemas.quality import (
    QualityRunOverview,
    QualitySourceSummary,
    RejectedRecordItem,
)
from backend.app.schemas.warehouse import (
    WarehouseCustomerItem,
    WarehouseProductItem,
    WarehouseSaleItem,
)
from src.load.quality_loader import (
    etl_rejected_records_table,
    etl_run_source_quality_table,
)
from src.load.warehouse_loader import (
    dim_customers_table,
    dim_products_table,
    fact_sales_table,
)

_platform_meta = MetaData(schema="platform")
_metadata_meta = MetaData(schema="metadata")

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

etl_jobs_table = Table(
    "etl_jobs",
    _platform_meta,
    Column("job_id", BigInteger, primary_key=True, autoincrement=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("run_id", BigInteger),
    Column("execution_mode", String(32), nullable=False),
    Column("dataset_scope", String(32), nullable=False, server_default="all"),
    Column("status", String(32), nullable=False),
    Column("current_stage", String(32), nullable=False),
    Column("records_processed", Integer, nullable=False, default=0),
    Column("records_accepted", Integer, nullable=False, default=0),
    Column("records_rejected", Integer, nullable=False, default=0),
    Column("error_message", Text),
    Column("attempt_count", Integer, nullable=False, default=0),
    Column("max_attempts", Integer, nullable=False, default=3),
    Column("worker_heartbeat_at", DateTime(timezone=True)),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("claim_token", String(64)),
    Column("claim_generation", BigInteger, nullable=False, default=0),
)

etl_pipeline_runs_table = Table(
    "etl_pipeline_runs",
    _metadata_meta,
    Column("run_id", BigInteger, primary_key=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("run_code", String(64)),
    Column("run_mode", String(32), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", String(32), nullable=False),
    Column("records_extracted", Integer, nullable=False, default=0),
    Column("records_loaded", Integer, nullable=False, default=0),
    Column("records_rejected", Integer, nullable=False, default=0),
    Column("error_message", Text),
)


def _row_to_job(row: Any) -> JobRecord:
    return JobRecord(
        job_id=int(row.job_id),
        workspace_id=int(row.workspace_id),
        project_id=int(row.project_id),
        run_id=int(row.run_id) if row.run_id is not None else None,
        execution_mode=str(row.execution_mode),
        status=row.status,
        current_stage=str(row.current_stage),
        records_processed=int(row.records_processed),
        records_accepted=int(row.records_accepted),
        records_rejected=int(row.records_rejected),
        error_message=row.error_message,
        attempt_count=int(row.attempt_count),
        max_attempts=int(row.max_attempts),
        worker_heartbeat_at=row.worker_heartbeat_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        created_at=row.created_at,
        claim_token=getattr(row, "claim_token", None),
        claim_generation=int(getattr(row, "claim_generation", 0) or 0),
        dataset_scope=str(getattr(row, "dataset_scope", "all") or "all"),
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


def _strip_outer_parens(expr: str) -> str:
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")"):
        depth = 0
        wraps_all = True
        for i, ch in enumerate(expr):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(expr) - 1:
                    wraps_all = False
                    break
        if wraps_all and depth == 0:
            expr = expr[1:-1].strip()
        else:
            break
    return expr


def _is_valid_m06_metadata(
    *,
    is_nullable: str | None,
    column_default: str | None,
    convalidated: bool | None,
    condef: str | None,
) -> bool:
    if is_nullable != "NO" or not column_default or not bool(convalidated) or not condef:
        return False
    normalized_default = re.sub(r"::[a-zA-Z0-9_ ]+", "", column_default).strip()
    if normalized_default != "'all'":
        return False

    cleaned = re.sub(r"::(?:character varying|varchar|text)(?:\[\])?", "", condef.strip())
    check_match = re.fullmatch(r"CHECK\s*\((.+)\)", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if not check_match:
        return False

    expr = _strip_outer_parens(check_match.group(1))
    any_match = re.fullmatch(
        r"\(?dataset_scope\)?\s*=\s*ANY\s*\(\s*\(?ARRAY\[([^\]]+)\]\)?\s*\)",
        expr,
        flags=re.IGNORECASE | re.DOTALL,
    )
    in_match = re.fullmatch(
        r"\(?dataset_scope\)?\s+IN\s*\(([^)]+)\)",
        expr,
        flags=re.IGNORECASE | re.DOTALL,
    )
    match = any_match or in_match
    if not match:
        return False

    raw_items = [item.strip() for item in match.group(1).split(",")]
    parsed_items: list[str] = []
    for item in raw_items:
        lit_match = re.fullmatch(r"'([^']*)'", item)
        if not lit_match:
            return False
        parsed_items.append(lit_match.group(1))

    expected = {"all", "products", "customers", "orders"}
    return len(parsed_items) == len(expected) and set(parsed_items) == expected


class SqlAlchemyPlatformRepository:
    """PostgreSQL-backed PlatformRepository using explicit short-lived transactions."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def verify_schema_ready(self) -> None:
        """Read-only check verifying DB connectivity and migrations 03, 04, 05, and 06."""
        with self._engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '1500';"))
            conn.execute(text("SET LOCAL statement_timeout = '2000';"))
            row = conn.execute(
                text(
                    """
                    SELECT
                        1 AS db_ok,
                        (
                            to_regclass('platform.users') IS NOT NULL
                            AND to_regclass('platform.workspaces') IS NOT NULL
                            AND to_regclass('platform.projects') IS NOT NULL
                            AND to_regclass('platform.pending_uploads') IS NOT NULL
                            AND to_regclass('platform.datasets') IS NOT NULL
                            AND to_regclass('platform.project_execution_locks') IS NOT NULL
                            AND to_regclass('platform.audit_logs') IS NOT NULL
                            AND to_regclass('platform.etl_jobs') IS NOT NULL
                        ) AS has_m03,
                        (
                            EXISTS (
                                SELECT 1
                                FROM information_schema.columns
                                WHERE table_schema = 'platform'
                                  AND table_name = 'etl_jobs'
                                  AND column_name = 'claim_token'
                            )
                            AND EXISTS (
                                SELECT 1
                                FROM information_schema.columns
                                WHERE table_schema = 'platform'
                                  AND table_name = 'etl_jobs'
                                  AND column_name = 'claim_generation'
                            )
                        ) AS has_m04,
                        (
                            to_regclass('platform.etl_run_source_quality') IS NOT NULL
                            AND to_regclass('platform.etl_rejected_records') IS NOT NULL
                        ) AS has_m05,
                        (
                            SELECT is_nullable
                            FROM information_schema.columns
                            WHERE table_schema = 'platform'
                              AND table_name = 'etl_jobs'
                              AND column_name = 'dataset_scope'
                        ) AS m06_is_nullable,
                        (
                            SELECT column_default
                            FROM information_schema.columns
                            WHERE table_schema = 'platform'
                              AND table_name = 'etl_jobs'
                              AND column_name = 'dataset_scope'
                        ) AS m06_default,
                        (
                            SELECT c.convalidated
                            FROM pg_constraint c
                            JOIN pg_class t ON t.oid = c.conrelid
                            JOIN pg_namespace n ON n.oid = t.relnamespace
                            WHERE n.nspname = 'platform'
                              AND t.relname = 'etl_jobs'
                              AND c.conname = 'chk_etl_jobs_dataset_scope'
                              AND c.contype = 'c'
                        ) AS m06_convalidated,
                        (
                            SELECT pg_get_constraintdef(c.oid)
                            FROM pg_constraint c
                            JOIN pg_class t ON t.oid = c.conrelid
                            JOIN pg_namespace n ON n.oid = t.relnamespace
                            WHERE n.nspname = 'platform'
                              AND t.relname = 'etl_jobs'
                              AND c.conname = 'chk_etl_jobs_dataset_scope'
                              AND c.contype = 'c'
                        ) AS m06_condef;
                    """
                )
            ).one()

        if row.db_ok != 1 or not bool(row.has_m03):
            raise RuntimeError(
                "PostgreSQL platform schema (migration 03) is not initialized. "
                "Apply sql/ddl/03_platform_and_workspace_isolation.sql first."
            )
        if not bool(row.has_m04):
            raise RuntimeError(
                "PostgreSQL worker claim schema (migration 04) is missing. "
                "Apply sql/ddl/04_worker_claim_ownership.sql first."
            )
        if not bool(row.has_m05):
            raise RuntimeError(
                "PostgreSQL data quality schema (migration 05) is missing. "
                "Apply sql/ddl/05_data_quality_persistence.sql first."
            )
        if not _is_valid_m06_metadata(
            is_nullable=getattr(row, "m06_is_nullable", None),
            column_default=getattr(row, "m06_default", None),
            convalidated=getattr(row, "m06_convalidated", None),
            condef=getattr(row, "m06_condef", None),
        ):
            raise RuntimeError(
                "PostgreSQL job dataset_scope schema (migration 06) is missing or incomplete. "
                "Apply sql/ddl/06_job_dataset_scope.sql first."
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
        self,
        workspace_id: int,
        project_id: int,
        upload_token: str,
        size_bytes: int,
        *,
        require_reserved: bool = False,
    ) -> bool:
        if require_reserved:
            state_guard = pending_uploads_table.c.uploaded_size_bytes == -1
        else:
            state_guard = or_(
                pending_uploads_table.c.uploaded_size_bytes.is_(None),
                pending_uploads_table.c.uploaded_size_bytes == -1,
            )
        stmt = (
            update(pending_uploads_table)
            .where(
                pending_uploads_table.c.workspace_id == workspace_id,
                pending_uploads_table.c.project_id == project_id,
                pending_uploads_table.c.upload_token == upload_token,
                state_guard,
            )
            .values(uploaded_size_bytes=size_bytes)
        )
        with self._engine.begin() as conn:
            res = conn.execute(stmt)
        return res.rowcount > 0

    def reserve_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> PendingUploadRecord:
        reserve_stmt = (
            update(pending_uploads_table)
            .where(
                pending_uploads_table.c.workspace_id == workspace_id,
                pending_uploads_table.c.project_id == project_id,
                pending_uploads_table.c.upload_token == upload_token,
                pending_uploads_table.c.uploaded_size_bytes.is_(None),
                pending_uploads_table.c.expires_at >= func.now(),
            )
            .values(uploaded_size_bytes=-1)
            .returning(pending_uploads_table)
        )
        inspect_stmt = select(pending_uploads_table).where(
            pending_uploads_table.c.workspace_id == workspace_id,
            pending_uploads_table.c.project_id == project_id,
            pending_uploads_table.c.upload_token == upload_token,
        )
        with self._engine.begin() as conn:
            reserved = conn.execute(reserve_stmt).fetchone()
            if reserved is None:
                existing = conn.execute(inspect_stmt).fetchone()
                if existing is None:
                    raise UploadTokenConsumedError("Upload token not found.")
                if datetime.now(timezone.utc) > existing.expires_at:
                    raise UploadTokenExpiredError("Upload token expired.")
                if existing.uploaded_size_bytes == -1:
                    raise UploadInProgressError("Upload is already in progress for this token.")
                raise UploadAlreadyReceivedError(
                    "Upload has already been received for this token."
                )
        return PendingUploadRecord(
            upload_token=reserved.upload_token,
            workspace_id=int(reserved.workspace_id),
            project_id=int(reserved.project_id),
            dataset_type=reserved.dataset_type,
            original_filename=reserved.original_filename,
            storage_key=reserved.storage_key,
            declared_size_bytes=int(reserved.declared_size_bytes),
            expires_at=reserved.expires_at,
            uploaded_size_bytes=int(reserved.uploaded_size_bytes)
            if reserved.uploaded_size_bytes is not None
            else None,
        )

    def release_upload_reservation(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> bool:
        stmt = (
            update(pending_uploads_table)
            .where(
                pending_uploads_table.c.workspace_id == workspace_id,
                pending_uploads_table.c.project_id == project_id,
                pending_uploads_table.c.upload_token == upload_token,
                pending_uploads_table.c.uploaded_size_bytes == -1,
            )
            .values(uploaded_size_bytes=None)
        )
        with self._engine.begin() as conn:
            res = conn.execute(stmt)
        return res.rowcount > 0

    def delete_pending_upload(
        self, workspace_id: int, project_id: int, upload_token: str
    ) -> bool:
        stmt = delete(pending_uploads_table).where(
            pending_uploads_table.c.workspace_id == workspace_id,
            pending_uploads_table.c.project_id == project_id,
            pending_uploads_table.c.upload_token == upload_token,
        )
        with self._engine.begin() as conn:
            res = conn.execute(stmt)
        return res.rowcount > 0

    def consume_pending_upload_and_create_dataset(
        self,
        workspace_id: int,
        project_id: int,
        upload_token: str,
        record: DatasetRecord,
        user_id: int | None = None,
    ) -> DatasetRecord:
        del_stmt = (
            delete(pending_uploads_table)
            .where(
                pending_uploads_table.c.workspace_id == workspace_id,
                pending_uploads_table.c.project_id == project_id,
                pending_uploads_table.c.upload_token == upload_token,
            )
            .returning(pending_uploads_table)
        )
        ins_stmt = (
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
                sample_records_json=[
                    {
                        k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                        for k, v in row.items()
                    }
                    for row in record.sample_records
                ],
                suggested_mapping_json=dict(record.suggested_mapping),
                column_mapping_json=dict(record.column_mapping),
            )
            .returning(datasets_table)
        )
        with self._engine.begin() as conn:
            pending_row = conn.execute(del_stmt).fetchone()
            if pending_row is None:
                raise UploadTokenConsumedError(
                    "Upload token has already been consumed or does not exist."
                )
            if datetime.now(timezone.utc) > pending_row.expires_at:
                raise UploadTokenExpiredError("Upload token expired.")
            if pending_row.uploaded_size_bytes is None or pending_row.uploaded_size_bytes < 0:
                raise ValueError("Uploaded file has not been received for this token.")

            ds_row = conn.execute(ins_stmt).one()
            conn.execute(
                insert(audit_logs_table).values(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    action="dataset.confirmed",
                    resource_type="dataset",
                    resource_id=str(ds_row.dataset_id),
                )
            )
        return _row_to_dataset(ds_row)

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
                sample_records_json=[
                    {
                        k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                        for k, v in row.items()
                    }
                    for row in record.sample_records
                ],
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

    def create_job(
        self,
        workspace_id: int,
        project_id: int,
        execution_mode: str,
        max_attempts: int = 3,
        dataset_scope: str = "all",
    ) -> JobRecord:
        stmt = (
            insert(etl_jobs_table)
            .values(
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
                attempt_count=0,
                max_attempts=max_attempts,
            )
            .returning(etl_jobs_table)
        )
        try:
            with self._engine.begin() as conn:
                r = conn.execute(stmt).one()
        except IntegrityError as exc:
            raise ActiveJobExistsError(
                "An active ETL job already exists for this project."
            ) from exc
        return _row_to_job(r)

    def list_jobs(
        self, workspace_id: int, project_id: int, limit: int = 50
    ) -> list[JobRecord]:
        stmt = (
            select(etl_jobs_table)
            .where(
                etl_jobs_table.c.workspace_id == workspace_id,
                etl_jobs_table.c.project_id == project_id,
            )
            .order_by(etl_jobs_table.c.created_at.desc(), etl_jobs_table.c.job_id.desc())
            .limit(limit)
        )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [_row_to_job(r) for r in rows]

    def get_job(
        self, workspace_id: int, project_id: int, job_id: int
    ) -> JobRecord | None:
        stmt = select(etl_jobs_table).where(
            etl_jobs_table.c.workspace_id == workspace_id,
            etl_jobs_table.c.project_id == project_id,
            etl_jobs_table.c.job_id == job_id,
        )
        with self._engine.connect() as conn:
            r = conn.execute(stmt).fetchone()
        return _row_to_job(r) if r is not None else None

    def get_project_last_job(
        self, workspace_id: int, project_id: int
    ) -> JobRecord | None:
        stmt = (
            select(etl_jobs_table)
            .where(
                etl_jobs_table.c.workspace_id == workspace_id,
                etl_jobs_table.c.project_id == project_id,
            )
            .order_by(etl_jobs_table.c.created_at.desc(), etl_jobs_table.c.job_id.desc())
            .limit(1)
        )
        with self._engine.connect() as conn:
            r = conn.execute(stmt).fetchone()
        return _row_to_job(r) if r is not None else None

    def get_dashboard_summary(
        self, workspace_id: int, limit_runs: int = 10
    ) -> DashboardSummaryData:
        agg_stmt = select(
            func.count().label("total_runs"),
            func.count().filter(etl_jobs_table.c.status == "completed").label("successful_runs"),
            func.count().filter(etl_jobs_table.c.status == "failed").label("failed_runs"),
            func.coalesce(func.sum(etl_jobs_table.c.records_processed), 0).label("total_processed"),
            func.coalesce(func.sum(etl_jobs_table.c.records_rejected), 0).label("total_rejected"),
        ).where(etl_jobs_table.c.workspace_id == workspace_id)

        recent_stmt = (
            select(
                etl_jobs_table,
                projects_table.c.name.label("project_name"),
                etl_pipeline_runs_table.c.run_code.label("run_code"),
            )
            .select_from(
                etl_jobs_table.join(
                    projects_table,
                    (etl_jobs_table.c.workspace_id == projects_table.c.workspace_id)
                    & (etl_jobs_table.c.project_id == projects_table.c.project_id),
                ).outerjoin(
                    etl_pipeline_runs_table,
                    (etl_jobs_table.c.workspace_id == etl_pipeline_runs_table.c.workspace_id)
                    & (etl_jobs_table.c.project_id == etl_pipeline_runs_table.c.project_id)
                    & (etl_jobs_table.c.run_id == etl_pipeline_runs_table.c.run_id),
                )
            )
            .where(etl_jobs_table.c.workspace_id == workspace_id)
            .order_by(etl_jobs_table.c.created_at.desc(), etl_jobs_table.c.job_id.desc())
            .limit(limit_runs)
        )

        with self._engine.connect() as conn:
            agg = conn.execute(agg_stmt).one()
            recent_rows = conn.execute(recent_stmt).all()

        recent_runs: list[DashboardRunItem] = []
        for r in recent_rows:
            recent_runs.append(
                DashboardRunItem(
                    run_id=int(r.run_id) if r.run_id is not None else int(r.job_id),
                    run_code=str(r.run_code) if r.run_code else f"job-{r.job_id}",
                    project_id=int(r.project_id),
                    project_name=str(r.project_name),
                    execution_mode=str(r.execution_mode),
                    status=r.status,
                    current_stage=str(r.current_stage),
                    records_processed=int(r.records_processed),
                    records_accepted=int(r.records_accepted),
                    records_rejected=int(r.records_rejected),
                    started_at=r.started_at or r.created_at,
                    finished_at=r.finished_at,
                    error_message=r.error_message,
                )
            )

        latest_status: JobStatus | None = recent_runs[0].status if recent_runs else None
        return DashboardSummaryData(
            total_runs=int(agg.total_runs),
            successful_runs=int(agg.successful_runs),
            failed_runs=int(agg.failed_runs),
            total_records_processed=int(agg.total_processed),
            total_records_rejected=int(agg.total_rejected),
            latest_status=latest_status,
            recent_runs=recent_runs,
        )

    @staticmethod
    def _escape_like(term: str) -> str:
        return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _paginate_warehouse_query(
        self,
        data_stmt: Any,
        count_stmt: Any,
        page: int,
        page_size: int,
        mapper: Any,
    ) -> WarehousePage:
        offset = (page - 1) * page_size
        with self._engine.connect() as conn:
            total = int(conn.execute(count_stmt).scalar_one())
            rows = conn.execute(data_stmt.limit(page_size).offset(offset)).all()
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return WarehousePage(
            items=[mapper(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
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
        dp = dim_products_table
        conditions: list[Any] = [
            dp.c.workspace_id == workspace_id,
            dp.c.project_id == project_id,
        ]
        if search and search.strip():
            pattern = f"%{self._escape_like(search.strip())}%"
            conditions.append(
                or_(
                    dp.c.title.ilike(pattern, escape="\\"),
                    dp.c.sku.ilike(pattern, escape="\\"),
                    dp.c.brand.ilike(pattern, escape="\\"),
                )
            )
        if category and category.strip():
            conditions.append(dp.c.category == category.strip())

        sort_map = {
            "product_id": dp.c.product_id,
            "title": dp.c.title,
            "unit_price": dp.c.unit_price,
            "stock": dp.c.stock,
            "updated_at": dp.c.updated_at,
        }
        sort_col = sort_map[sort_by]
        primary_order = sort_col.desc() if sort_dir == "desc" else sort_col.asc()

        count_stmt = select(func.count()).select_from(dp).where(*conditions)
        data_stmt = (
            select(dp)
            .where(*conditions)
            .order_by(primary_order, dp.c.product_key.asc())
        )
        return self._paginate_warehouse_query(
            data_stmt,
            count_stmt,
            page,
            page_size,
            lambda r: WarehouseProductItem(
                product_id=int(r.product_id),
                title=str(r.title),
                category=str(r.category),
                brand=str(r.brand),
                sku=r.sku,
                unit_price=float(r.unit_price),
                discount_percentage=float(r.discount_percentage),
                rating=float(r.rating) if r.rating is not None else None,
                stock=int(r.stock),
                availability_status=r.availability_status,
                updated_at=r.updated_at,
            ),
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
        dc = dim_customers_table
        conditions: list[Any] = [
            dc.c.workspace_id == workspace_id,
            dc.c.project_id == project_id,
        ]
        if search and search.strip():
            pattern = f"%{self._escape_like(search.strip())}%"
            conditions.append(
                or_(
                    dc.c.full_name.ilike(pattern, escape="\\"),
                    dc.c.email.ilike(pattern, escape="\\"),
                    dc.c.customer_id.ilike(pattern, escape="\\"),
                )
            )
        if segment and segment.strip():
            conditions.append(dc.c.segment == segment.strip())
        if country and country.strip():
            conditions.append(dc.c.country == country.strip())

        sort_map = {
            "customer_id": dc.c.customer_id,
            "full_name": dc.c.full_name,
            "signup_date": dc.c.signup_date,
            "updated_at": dc.c.updated_at,
        }
        sort_col = sort_map[sort_by]
        primary_order = sort_col.desc() if sort_dir == "desc" else sort_col.asc()

        count_stmt = select(func.count()).select_from(dc).where(*conditions)
        data_stmt = (
            select(dc)
            .where(*conditions)
            .order_by(primary_order, dc.c.customer_key.asc())
        )
        return self._paginate_warehouse_query(
            data_stmt,
            count_stmt,
            page,
            page_size,
            lambda r: WarehouseCustomerItem(
                customer_id=str(r.customer_id),
                full_name=str(r.full_name),
                email=str(r.email),
                city=r.city,
                country=r.country,
                segment=r.segment,
                signup_date=r.signup_date,
                updated_at=r.updated_at,
            ),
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
        fs = fact_sales_table
        dp = dim_products_table
        dc = dim_customers_table

        joined = fs.join(
            dp,
            (fs.c.workspace_id == dp.c.workspace_id)
            & (fs.c.project_id == dp.c.project_id)
            & (fs.c.product_key == dp.c.product_key),
        ).join(
            dc,
            (fs.c.workspace_id == dc.c.workspace_id)
            & (fs.c.project_id == dc.c.project_id)
            & (fs.c.customer_key == dc.c.customer_key),
        )

        conditions: list[Any] = [
            fs.c.workspace_id == workspace_id,
            fs.c.project_id == project_id,
        ]
        if order_id and order_id.strip():
            pattern = f"%{self._escape_like(order_id.strip())}%"
            conditions.append(fs.c.order_id.ilike(pattern, escape="\\"))
        if order_status and order_status.strip():
            conditions.append(fs.c.order_status == order_status.strip())
        if date_from is not None:
            conditions.append(fs.c.order_date >= date_from)
        if date_to is not None:
            conditions.append(fs.c.order_date <= date_to)

        sort_map = {
            "order_date": fs.c.order_date,
            "net_amount": fs.c.net_amount,
            "quantity": fs.c.quantity,
            "order_id": fs.c.order_id,
        }
        sort_col = sort_map[sort_by]
        primary_order = sort_col.desc() if sort_dir == "desc" else sort_col.asc()

        count_stmt = select(func.count()).select_from(joined).where(*conditions)
        data_stmt = (
            select(
                fs.c.order_id,
                fs.c.order_item_id,
                fs.c.order_date,
                dp.c.product_id,
                dp.c.title.label("product_title"),
                dp.c.category.label("product_category"),
                dc.c.customer_id,
                dc.c.full_name.label("customer_name"),
                fs.c.quantity,
                fs.c.unit_price,
                fs.c.discount_amount,
                fs.c.net_amount,
                fs.c.order_status,
            )
            .select_from(joined)
            .where(*conditions)
            .order_by(
                primary_order,
                fs.c.order_id.asc(),
                fs.c.order_item_id.asc(),
                fs.c.sales_key.asc(),
            )
        )
        return self._paginate_warehouse_query(
            data_stmt,
            count_stmt,
            page,
            page_size,
            lambda r: WarehouseSaleItem(
                order_id=str(r.order_id),
                order_item_id=int(r.order_item_id),
                order_date=r.order_date,
                product_id=int(r.product_id),
                product_title=str(r.product_title),
                product_category=str(r.product_category),
                customer_id=str(r.customer_id),
                customer_name=str(r.customer_name),
                quantity=int(r.quantity),
                unit_price=float(r.unit_price),
                discount_amount=float(r.discount_amount),
                net_amount=float(r.net_amount),
                order_status=str(r.order_status),
            ),
        )

    @staticmethod
    def _build_quality_run_overview(
        run_row: Any,
        source_rows: list[Any],
    ) -> QualityRunOverview:
        sources: list[QualitySourceSummary] = []
        for s in source_rows:
            input_count = int(s.input_count)
            rejected_count = int(s.rejected_count)
            rate = round((100.0 * rejected_count / input_count), 2) if input_count > 0 else 0.0
            sources.append(
                QualitySourceSummary(
                    source_name=s.source_name,
                    input_count=input_count,
                    valid_count=int(s.valid_count),
                    rejected_count=rejected_count,
                    rejection_rate_pct=rate,
                    rejection_summary=dict(s.rejection_summary_json or {}),
                    has_artifact=bool(s.quarantine_storage_key),
                )
            )
        return QualityRunOverview(
            run_id=int(run_row.run_id),
            run_code=run_row.run_code,
            run_mode=str(run_row.run_mode),
            status=str(run_row.status),
            started_at=run_row.started_at,
            finished_at=run_row.finished_at,
            records_extracted=int(run_row.records_extracted),
            records_loaded=int(run_row.records_loaded),
            records_rejected=int(run_row.records_rejected),
            error_message=run_row.error_message,
            sources=sources,
        )

    def list_quality_runs(
        self, workspace_id: int, project_id: int, limit: int = 20
    ) -> list[QualityRunOverview]:
        runs_stmt = (
            select(etl_pipeline_runs_table)
            .where(
                etl_pipeline_runs_table.c.workspace_id == workspace_id,
                etl_pipeline_runs_table.c.project_id == project_id,
            )
            .order_by(etl_pipeline_runs_table.c.run_id.desc())
            .limit(limit)
        )
        with self._engine.connect() as conn:
            run_rows = conn.execute(runs_stmt).all()
            if not run_rows:
                return []
            run_ids = [int(r.run_id) for r in run_rows]
            src_stmt = (
                select(etl_run_source_quality_table)
                .where(
                    etl_run_source_quality_table.c.workspace_id == workspace_id,
                    etl_run_source_quality_table.c.project_id == project_id,
                    etl_run_source_quality_table.c.run_id.in_(run_ids),
                )
                .order_by(etl_run_source_quality_table.c.quality_id.asc())
            )
            src_rows = conn.execute(src_stmt).all()

        by_run: dict[int, list[Any]] = {}
        for s in src_rows:
            by_run.setdefault(int(s.run_id), []).append(s)
        return [self._build_quality_run_overview(r, by_run.get(int(r.run_id), [])) for r in run_rows]

    def get_quality_run(
        self, workspace_id: int, project_id: int, run_id: int
    ) -> QualityRunOverview | None:
        run_stmt = select(etl_pipeline_runs_table).where(
            etl_pipeline_runs_table.c.workspace_id == workspace_id,
            etl_pipeline_runs_table.c.project_id == project_id,
            etl_pipeline_runs_table.c.run_id == run_id,
        )
        src_stmt = (
            select(etl_run_source_quality_table)
            .where(
                etl_run_source_quality_table.c.workspace_id == workspace_id,
                etl_run_source_quality_table.c.project_id == project_id,
                etl_run_source_quality_table.c.run_id == run_id,
            )
            .order_by(etl_run_source_quality_table.c.quality_id.asc())
        )
        with self._engine.connect() as conn:
            run_row = conn.execute(run_stmt).fetchone()
            if run_row is None:
                return None
            src_rows = conn.execute(src_stmt).all()
        return self._build_quality_run_overview(run_row, list(src_rows))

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
        rr = etl_rejected_records_table
        conditions: list[Any] = [
            rr.c.workspace_id == workspace_id,
            rr.c.project_id == project_id,
            rr.c.run_id == run_id,
        ]
        if source_name and source_name.strip():
            conditions.append(rr.c.source_name == source_name.strip())

        count_stmt = select(func.count()).select_from(rr).where(*conditions)
        data_stmt = (
            select(rr)
            .where(*conditions)
            .order_by(rr.c.source_name.asc(), rr.c.row_number.asc(), rr.c.rejected_id.asc())
        )
        return self._paginate_warehouse_query(
            data_stmt,
            count_stmt,
            page,
            page_size,
            lambda r: RejectedRecordItem(
                rejected_id=int(r.rejected_id),
                source_name=r.source_name,
                row_number=int(r.row_number),
                raw_record=dict(r.raw_record_json or {}),
                rejection_reasons=list(r.rejection_reasons_json or []),
                created_at=r.created_at,
            ),
        )

    def get_quarantine_artifact_key(
        self, workspace_id: int, project_id: int, run_id: int, source_name: str
    ) -> str | None:
        stmt = select(etl_run_source_quality_table.c.quarantine_storage_key).where(
            etl_run_source_quality_table.c.workspace_id == workspace_id,
            etl_run_source_quality_table.c.project_id == project_id,
            etl_run_source_quality_table.c.run_id == run_id,
            etl_run_source_quality_table.c.source_name == source_name,
        )
        with self._engine.connect() as conn:
            return conn.execute(stmt).scalar_one_or_none()

    def get_project_analytics(
        self,
        workspace_id: int,
        project_id: int,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        order_status: str | None = None,
        top_limit: int = 10,
    ) -> AnalyticsOverviewResponse:
        fs = fact_sales_table
        dp = dim_products_table
        dc = dim_customers_table

        conditions: list[Any] = [
            fs.c.workspace_id == workspace_id,
            fs.c.project_id == project_id,
        ]
        if date_from is not None:
            conditions.append(fs.c.order_date >= date_from)
        if date_to is not None:
            conditions.append(fs.c.order_date <= date_to)
        if order_status and order_status.strip():
            conditions.append(fs.c.order_status == order_status.strip())

        distinct_orders = func.count(func.distinct(fs.c.order_id))
        gross_rev_expr = func.coalesce(func.sum(fs.c.quantity * fs.c.unit_price), 0)
        discount_expr = func.coalesce(func.sum(fs.c.discount_amount), 0)
        net_rev_expr = func.coalesce(func.sum(fs.c.net_amount), 0)
        units_expr = func.coalesce(func.sum(fs.c.quantity), 0)

        kpi_stmt = select(
            distinct_orders.label("total_orders"),
            func.count().label("total_order_items"),
            units_expr.label("total_units_sold"),
            gross_rev_expr.label("gross_revenue"),
            discount_expr.label("total_discounts"),
            net_rev_expr.label("total_net_revenue"),
        ).where(*conditions)

        month_col = cast(func.date_trunc("month", fs.c.order_date), Date).label("sales_month")
        trend_stmt = (
            select(
                month_col,
                distinct_orders.label("total_orders"),
                func.count().label("total_order_items"),
                units_expr.label("total_units_sold"),
                net_rev_expr.label("monthly_net_revenue"),
                discount_expr.label("monthly_discounts"),
            )
            .where(*conditions)
            .group_by(month_col)
            .order_by(month_col.asc())
        )

        prod_join = fs.join(
            dp,
            (fs.c.workspace_id == dp.c.workspace_id)
            & (fs.c.project_id == dp.c.project_id)
            & (fs.c.product_key == dp.c.product_key),
        )
        top_prod_stmt = (
            select(
                dp.c.product_id,
                dp.c.title,
                dp.c.category,
                dp.c.brand,
                distinct_orders.label("order_count"),
                units_expr.label("units_sold"),
                net_rev_expr.label("net_revenue"),
                func.coalesce(func.avg(fs.c.unit_price), 0).label("avg_selling_price"),
            )
            .select_from(prod_join)
            .where(*conditions)
            .group_by(dp.c.product_id, dp.c.title, dp.c.category, dp.c.brand)
            .order_by(net_rev_expr.desc(), units_expr.desc(), dp.c.product_id.asc())
            .limit(top_limit)
        )

        cat_stmt = (
            select(
                dp.c.category,
                func.count(func.distinct(dp.c.product_key)).label("products_with_sales"),
                distinct_orders.label("total_orders"),
                units_expr.label("total_units_sold"),
                discount_expr.label("total_discounts"),
                net_rev_expr.label("net_revenue"),
            )
            .select_from(prod_join)
            .where(*conditions)
            .group_by(dp.c.category)
            .order_by(net_rev_expr.desc(), dp.c.category.asc())
        )

        cust_join = fs.join(
            dc,
            (fs.c.workspace_id == dc.c.workspace_id)
            & (fs.c.project_id == dc.c.project_id)
            & (fs.c.customer_key == dc.c.customer_key),
        )
        segment_expr = func.coalesce(dc.c.segment, "Unassigned").label("segment")
        seg_stmt = (
            select(
                segment_expr,
                func.count(func.distinct(dc.c.customer_key)).label("customers_with_orders"),
                distinct_orders.label("total_orders"),
                units_expr.label("total_units_sold"),
                net_rev_expr.label("net_revenue"),
            )
            .select_from(cust_join)
            .where(*conditions)
            .group_by(segment_expr)
            .order_by(net_rev_expr.desc(), segment_expr.asc())
        )

        with self._engine.connect() as conn:
            kpi_row = conn.execute(kpi_stmt).one()
            trend_rows = conn.execute(trend_stmt).all()
            prod_rows = conn.execute(top_prod_stmt).all()
            cat_rows = conn.execute(cat_stmt).all()
            seg_rows = conn.execute(seg_stmt).all()

        total_orders = int(kpi_row.total_orders)
        total_net_rev = round(float(kpi_row.total_net_revenue), 2)
        aov = round(total_net_rev / total_orders, 2) if total_orders > 0 else 0.0

        kpis = AnalyticsKpis(
            total_orders=total_orders,
            total_order_items=int(kpi_row.total_order_items),
            total_units_sold=int(kpi_row.total_units_sold),
            gross_revenue=round(float(kpi_row.gross_revenue), 2),
            total_discounts=round(float(kpi_row.total_discounts), 2),
            total_net_revenue=total_net_rev,
            avg_order_value=aov,
        )

        monthly_trend = [
            MonthlyTrendPoint(
                sales_month=r.sales_month,
                total_orders=int(r.total_orders),
                total_order_items=int(r.total_order_items),
                total_units_sold=int(r.total_units_sold),
                monthly_net_revenue=round(float(r.monthly_net_revenue), 2),
                monthly_discounts=round(float(r.monthly_discounts), 2),
            )
            for r in trend_rows
        ]

        top_products = [
            TopProductAnalytics(
                product_id=int(r.product_id),
                title=str(r.title),
                category=str(r.category),
                brand=str(r.brand),
                order_count=int(r.order_count),
                units_sold=int(r.units_sold),
                net_revenue=round(float(r.net_revenue), 2),
                avg_selling_price=round(float(r.avg_selling_price), 2),
            )
            for r in prod_rows
        ]

        cat_total_rev = sum(float(r.net_revenue) for r in cat_rows)
        category_performance = [
            CategoryPerformanceItem(
                category=str(r.category),
                products_with_sales=int(r.products_with_sales),
                total_orders=int(r.total_orders),
                total_units_sold=int(r.total_units_sold),
                total_discounts=round(float(r.total_discounts), 2),
                net_revenue=round(float(r.net_revenue), 2),
                revenue_share_pct=round((100.0 * float(r.net_revenue) / cat_total_rev), 2)
                if cat_total_rev > 0
                else 0.0,
            )
            for r in cat_rows
        ]

        customer_segments = []
        for r in seg_rows:
            seg_orders = int(r.total_orders)
            seg_rev = round(float(r.net_revenue), 2)
            customer_segments.append(
                CustomerSegmentItem(
                    segment=str(r.segment),
                    customers_with_orders=int(r.customers_with_orders),
                    total_orders=seg_orders,
                    total_units_sold=int(r.total_units_sold),
                    net_revenue=seg_rev,
                    avg_order_value=round(seg_rev / seg_orders, 2) if seg_orders > 0 else 0.0,
                )
            )

        return AnalyticsOverviewResponse(
            kpis=kpis,
            monthly_trend=monthly_trend,
            top_products=top_products,
            category_performance=category_performance,
            customer_segments=customer_segments,
        )
