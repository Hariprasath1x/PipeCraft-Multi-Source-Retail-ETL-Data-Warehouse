"""ETL pipeline run logging and watermark persistence in PostgreSQL metadata schema."""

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
    Column("pipeline_name", String(100), primary_key=True),
    Column("last_watermark_ts", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


def start_pipeline_run(
    conn: Connection,
    pipeline_name: str,
    run_mode: str,
    run_code: str,
) -> int:
    """Insert a new 'running' entry in metadata.etl_pipeline_runs and return run_id."""
    stmt = (
        insert(etl_pipeline_runs_table)
        .values(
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
    logger.info("Started ETL run_id=%d (run_code=%s, mode=%s)", run_id, run_code, run_mode)
    return run_id


def complete_pipeline_run(
    conn: Connection,
    run_id: int,
    status: str,
    records_extracted: int,
    records_loaded: int,
    records_rejected: int,
    error_message: str | None = None,
) -> None:
    """Update an etl_pipeline_runs row with final status, counts, and finish timestamp."""
    stmt = (
        update(etl_pipeline_runs_table)
        .where(etl_pipeline_runs_table.c.run_id == run_id)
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


def get_watermark(conn: Connection, source_name: str) -> datetime | None:
    """Fetch the last processed watermark timestamp for a source, or None on first run."""
    stmt = select(etl_watermarks_table.c.last_watermark_ts).where(
        etl_watermarks_table.c.pipeline_name == source_name
    )
    return conn.execute(stmt).scalar_one_or_none()


def upsert_watermark(
    conn: Connection,
    source_name: str,
    watermark_ts: datetime,
) -> None:
    """Create or advance the watermark for a source inside the caller's transaction."""
    stmt = pg_insert(etl_watermarks_table).values(
        pipeline_name=source_name,
        last_watermark_ts=watermark_ts,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[etl_watermarks_table.c.pipeline_name],
        set_={
            "last_watermark_ts": stmt.excluded.last_watermark_ts,
            "updated_at": func.now(),
        },
    )
    conn.execute(stmt)
    logger.info("Updated watermark for '%s' to %s", source_name, watermark_ts.isoformat())
