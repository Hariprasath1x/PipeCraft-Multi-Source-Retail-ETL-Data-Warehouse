"""ETL pipeline run logging, job completion, and watermark persistence."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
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
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection

from src.utils.logger import get_logger

logger = get_logger(__name__)

_meta_schema = MetaData(schema="metadata")

etl_pipeline_runs_table = Table(
    "etl_pipeline_runs",
    _meta_schema,
    Column("run_id", BigInteger, primary_key=True, autoincrement=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("run_code", String(64)),
    Column("pipeline_name", String(100), nullable=False),
    Column("run_mode", String(32), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", String(32), nullable=False),
    Column("records_extracted", Integer, nullable=False, default=0),
    Column("records_loaded", Integer, nullable=False, default=0),
    Column("records_rejected", Integer, nullable=False, default=0),
    Column("error_message", Text),
)

etl_watermarks_table = Table(
    "etl_watermarks",
    _meta_schema,
    Column("workspace_id", BigInteger, primary_key=True),
    Column("project_id", BigInteger, primary_key=True),
    Column("pipeline_name", String(100), primary_key=True),
    Column("last_watermark_ts", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


def start_pipeline_run(
    conn: Connection,
    pipeline_name: str,
    run_mode: str,
    run_code: str,
    workspace_id: int = 1,
    project_id: int = 1,
) -> int:
    """Insert a new 'running' entry in metadata.etl_pipeline_runs and return run_id."""
    stmt = (
        insert(etl_pipeline_runs_table)
        .values(
            workspace_id=workspace_id,
            project_id=project_id,
            run_code=run_code,
            pipeline_name=pipeline_name,
            run_mode=run_mode,
            status="running",
            records_extracted=0,
            records_loaded=0,
            records_rejected=0,
        )
        .returning(etl_pipeline_runs_table.c.run_id)
    )
    run_id = int(conn.execute(stmt).scalar_one())
    logger.info(
        "Started ETL run_id=%d (run_code=%s, mode=%s, ws=%d, proj=%d)",
        run_id,
        run_code,
        run_mode,
        workspace_id,
        project_id,
    )
    return run_id


def complete_pipeline_run(
    conn: Connection,
    run_id: int,
    status: str,
    records_extracted: int,
    records_loaded: int,
    records_rejected: int,
    error_message: str | None = None,
    workspace_id: int = 1,
    project_id: int = 1,
) -> None:
    """Update an etl_pipeline_runs row scoped to (workspace_id, project_id)."""
    stmt = (
        update(etl_pipeline_runs_table)
        .where(
            etl_pipeline_runs_table.c.run_id == run_id,
            etl_pipeline_runs_table.c.workspace_id == workspace_id,
            etl_pipeline_runs_table.c.project_id == project_id,
        )
        .values(
            finished_at=func.now(),
            status=status,
            records_extracted=records_extracted,
            records_loaded=records_loaded,
            records_rejected=records_rejected,
            error_message=error_message,
        )
    )
    conn.execute(stmt)
    logger.info(
        "Completed ETL run_id=%d: status=%s, extracted=%d, loaded=%d, rejected=%d",
        run_id,
        status,
        records_extracted,
        records_loaded,
        records_rejected,
    )


def get_run_status(
    conn: Connection,
    run_id: int,
    workspace_id: int = 1,
    project_id: int = 1,
) -> str | None:
    """Fetch the current status of a pipeline run (used for uncertain-commit reconciliation)."""
    stmt = select(etl_pipeline_runs_table.c.status).where(
        etl_pipeline_runs_table.c.run_id == run_id,
        etl_pipeline_runs_table.c.workspace_id == workspace_id,
        etl_pipeline_runs_table.c.project_id == project_id,
    )
    return conn.execute(stmt).scalar_one_or_none()


class JobNotFoundError(RuntimeError):
    """Raised when a job update affects zero rows for the given workspace/project."""


class JobOwnershipError(JobNotFoundError):
    """Raised when a worker no longer owns the active claim token/generation for a job."""


def link_job_to_run(
    conn: Connection,
    job_id: int,
    workspace_id: int,
    project_id: int,
    run_id: int,
    stage: str = "extracting",
    claim_token: str | None = None,
    claim_generation: int | None = None,
    increment_attempt: bool = False,
) -> None:
    """Link a platform.etl_jobs row to its metadata.etl_pipeline_runs row."""
    attempt_sql = "attempt_count = attempt_count + 1," if increment_attempt else ""
    claim_where = (
        "AND status = 'queued' AND claim_token = :claim_token AND claim_generation = :claim_generation"
        if claim_token is not None and claim_generation is not None
        else ""
    )
    params: dict[str, object] = {
        "job_id": job_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "run_id": run_id,
        "stage": stage,
    }
    if claim_token is not None and claim_generation is not None:
        params["claim_token"] = claim_token
        params["claim_generation"] = claim_generation

    res = conn.execute(
        text(
            f"""
            UPDATE platform.etl_jobs
            SET run_id = :run_id,
                status = :stage,
                current_stage = :stage,
                {attempt_sql}
                started_at = COALESCE(started_at, NOW()),
                worker_heartbeat_at = NOW()
            WHERE job_id = :job_id
              AND workspace_id = :workspace_id
              AND project_id = :project_id
              {claim_where};
            """
        ),
        params,
    )
    if res.rowcount == 0:
        if claim_token is not None:
            raise JobOwnershipError(
                f"Claim ownership lost for job_id={job_id} (ws={workspace_id}, proj={project_id})."
            )
        raise JobNotFoundError(
            f"ETL job_id={job_id} not found in (ws={workspace_id}, proj={project_id})."
        )


def update_job_stage(
    conn: Connection,
    job_id: int,
    workspace_id: int,
    project_id: int,
    stage: str,
    claim_token: str | None = None,
    claim_generation: int | None = None,
) -> None:
    """Update current_stage, status, and worker_heartbeat_at on platform.etl_jobs."""
    claim_where = (
        "AND claim_token = :claim_token AND claim_generation = :claim_generation"
        if claim_token is not None and claim_generation is not None
        else ""
    )
    params: dict[str, object] = {
        "job_id": job_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "stage": stage,
    }
    if claim_token is not None and claim_generation is not None:
        params["claim_token"] = claim_token
        params["claim_generation"] = claim_generation

    res = conn.execute(
        text(
            f"""
            UPDATE platform.etl_jobs
            SET status = :stage,
                current_stage = :stage,
                worker_heartbeat_at = NOW()
            WHERE job_id = :job_id
              AND workspace_id = :workspace_id
              AND project_id = :project_id
              {claim_where};
            """
        ),
        params,
    )
    if res.rowcount == 0:
        if claim_token is not None:
            raise JobOwnershipError(
                f"Claim ownership lost for job_id={job_id} (ws={workspace_id}, proj={project_id})."
            )
        raise JobNotFoundError(
            f"ETL job_id={job_id} not found in (ws={workspace_id}, proj={project_id})."
        )


def complete_job_in_tx(
    conn: Connection,
    job_id: int,
    workspace_id: int,
    project_id: int,
    status: str,
    records_processed: int,
    records_accepted: int,
    records_rejected: int,
    error_message: str | None = None,
    claim_token: str | None = None,
    claim_generation: int | None = None,
) -> None:
    """Atomically finalize platform.etl_jobs inside TX 2 (or TX 3 on failure)."""
    claim_where = (
        "AND claim_token = :claim_token AND claim_generation = :claim_generation"
        if claim_token is not None and claim_generation is not None
        else ""
    )
    params: dict[str, object] = {
        "job_id": job_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "status": status,
        "records_processed": records_processed,
        "records_accepted": records_accepted,
        "records_rejected": records_rejected,
        "error_message": error_message,
    }
    if claim_token is not None and claim_generation is not None:
        params["claim_token"] = claim_token
        params["claim_generation"] = claim_generation

    claim_token_sql = "claim_token = NULL," if status == "completed" else ""
    res = conn.execute(
        text(
            f"""
            UPDATE platform.etl_jobs
            SET status = :status,
                current_stage = :status,
                records_processed = :records_processed,
                records_accepted = :records_accepted,
                records_rejected = :records_rejected,
                error_message = :error_message,
                {claim_token_sql}
                worker_heartbeat_at = NOW(),
                finished_at = NOW()
            WHERE job_id = :job_id
              AND workspace_id = :workspace_id
              AND project_id = :project_id
              {claim_where};
            """
        ),
        params,
    )
    if res.rowcount == 0:
        if claim_token is not None:
            raise JobOwnershipError(
                f"Claim ownership lost for job_id={job_id} (ws={workspace_id}, proj={project_id})."
            )
        raise JobNotFoundError(
            f"ETL job_id={job_id} not found in (ws={workspace_id}, proj={project_id})."
        )


def get_watermark(
    conn: Connection,
    source_name: str,
    workspace_id: int = 1,
    project_id: int = 1,
) -> datetime | None:
    """Fetch the last processed watermark timestamp for a source in (workspace_id, project_id)."""
    stmt = select(etl_watermarks_table.c.last_watermark_ts).where(
        etl_watermarks_table.c.workspace_id == workspace_id,
        etl_watermarks_table.c.project_id == project_id,
        etl_watermarks_table.c.pipeline_name == source_name,
    )
    return conn.execute(stmt).scalar_one_or_none()


def upsert_watermark(
    conn: Connection,
    source_name: str,
    watermark_ts: datetime,
    workspace_id: int = 1,
    project_id: int = 1,
) -> None:
    """Create or advance the watermark for a source in (workspace_id, project_id)."""
    stmt = pg_insert(etl_watermarks_table).values(
        workspace_id=workspace_id,
        project_id=project_id,
        pipeline_name=source_name,
        last_watermark_ts=watermark_ts,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[
            etl_watermarks_table.c.workspace_id,
            etl_watermarks_table.c.project_id,
            etl_watermarks_table.c.pipeline_name,
        ],
        set_={
            "last_watermark_ts": stmt.excluded.last_watermark_ts,
            "updated_at": func.now(),
        },
    )
    conn.execute(stmt)
    logger.info(
        "Updated watermark for '%s' (ws=%d, proj=%d) to %s",
        source_name,
        workspace_id,
        project_id,
        watermark_ts.isoformat(),
    )
