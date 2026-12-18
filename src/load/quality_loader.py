"""Idempotent PostgreSQL persistence and artifact upload for ETL data quality."""

from __future__ import annotations

from typing import Any

import pandas as pd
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
)
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from sqlalchemy.engine import Connection

from src.transform.coordinator import TransformationBatchResult

_platform_meta = MetaData(schema="platform")

etl_run_source_quality_table = Table(
    "etl_run_source_quality",
    _platform_meta,
    Column("quality_id", BigInteger, primary_key=True, autoincrement=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("run_id", BigInteger, nullable=False),
    Column("job_id", BigInteger),
    Column("source_name", String(32), nullable=False),
    Column("input_count", Integer, nullable=False, default=0),
    Column("valid_count", Integer, nullable=False, default=0),
    Column("rejected_count", Integer, nullable=False, default=0),
    Column("rejection_summary_json", JSONB, nullable=False),
    Column("quarantine_storage_key", Text),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

etl_rejected_records_table = Table(
    "etl_rejected_records",
    _platform_meta,
    Column("rejected_id", BigInteger, primary_key=True, autoincrement=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("run_id", BigInteger, nullable=False),
    Column("source_name", String(32), nullable=False),
    Column("row_number", Integer, nullable=False),
    Column("raw_record_json", JSONB, nullable=False),
    Column("rejection_reasons_json", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


def _json_safe_value(val: Any) -> Any:
    if val is None or (isinstance(val, float) and pd.isna(val)) or pd.isna(val):
        return None
    if hasattr(val, "item"):
        return val.item()
    if isinstance(val, (str, int, float, bool)):
        return val
    return str(val)


def upload_quarantine_artifacts(
    batch: TransformationBatchResult,
    *,
    workspace_id: int,
    project_id: int,
    run_code: str,
    storage: Any,
) -> dict[str, str | None]:
    """Upload non-empty rejected CSV artifacts to StorageBackend and return storage keys."""
    keys: dict[str, str | None] = {}
    for result in (batch.products, batch.customers, batch.orders):
        if result.rejected_df.empty:
            keys[result.source_name] = None
            continue
        out_df = result.rejected_df.copy()
        if "source_row_number" in out_df.columns and "row_number" not in out_df.columns:
            out_df = out_df.rename(columns={"source_row_number": "row_number"})
        out_df["source_name"] = result.source_name
        out_df["pipeline_run_id"] = run_code
        csv_bytes = out_df.to_csv(index=False).encode("utf-8")
        key = (
            f"workspaces/{workspace_id}/projects/{project_id}"
            f"/quarantine/{run_code}/{result.source_name}_rejected.csv"
        )
        storage.put_bytes(key, csv_bytes)
        keys[result.source_name] = key
    return keys


def persist_run_quality(
    conn: Connection,
    *,
    workspace_id: int,
    project_id: int,
    run_id: int,
    job_id: int | None,
    batch: TransformationBatchResult,
    quarantine_keys: dict[str, str | None] | None = None,
    selected_sources: tuple[str, ...] = ("products", "customers", "orders"),
) -> None:
    """Idempotently persist per-source quality summaries and rejected rows."""
    key_map = quarantine_keys or {}
    source_rows: list[dict[str, Any]] = []
    rejected_rows: list[dict[str, Any]] = []

    for result in (batch.products, batch.customers, batch.orders):
        if result.source_name not in selected_sources:
            continue
        source_rows.append(
            {
                "workspace_id": workspace_id,
                "project_id": project_id,
                "run_id": run_id,
                "job_id": job_id,
                "source_name": result.source_name,
                "input_count": int(result.input_count),
                "valid_count": int(result.valid_count),
                "rejected_count": int(result.rejected_count),
                "rejection_summary_json": dict(result.rejection_summary),
                "quarantine_storage_key": key_map.get(result.source_name),
            }
        )

        if not result.rejected_df.empty:
            records = result.rejected_df.to_dict(orient="records")
            for idx, rec in enumerate(records, start=1):
                row_num_raw = rec.get("source_row_number")
                row_num = int(row_num_raw) if row_num_raw is not None else idx
                reasons_raw = str(rec.get("rejection_reasons") or "")
                reasons = [r.strip() for r in reasons_raw.split(";") if r.strip()]
                raw_payload = {
                    str(k): _json_safe_value(v)
                    for k, v in rec.items()
                    if k not in ("rejection_reasons", "source_row_number")
                }
                rejected_rows.append(
                    {
                        "workspace_id": workspace_id,
                        "project_id": project_id,
                        "run_id": run_id,
                        "source_name": result.source_name,
                        "row_number": row_num,
                        "raw_record_json": raw_payload,
                        "rejection_reasons_json": reasons,
                    }
                )

    if source_rows:
        q_stmt = pg_insert(etl_run_source_quality_table).values(source_rows)
        q_stmt = q_stmt.on_conflict_do_update(
            constraint="uq_quality_ws_proj_run_source",
            set_={
                "job_id": q_stmt.excluded.job_id,
                "input_count": q_stmt.excluded.input_count,
                "valid_count": q_stmt.excluded.valid_count,
                "rejected_count": q_stmt.excluded.rejected_count,
                "rejection_summary_json": q_stmt.excluded.rejection_summary_json,
                "quarantine_storage_key": q_stmt.excluded.quarantine_storage_key,
            },
        )
        conn.execute(q_stmt)

    if rejected_rows:
        r_stmt = pg_insert(etl_rejected_records_table).values(rejected_rows)
        r_stmt = r_stmt.on_conflict_do_update(
            constraint="uq_rejected_ws_proj_run_source_row",
            set_={
                "raw_record_json": r_stmt.excluded.raw_record_json,
                "rejection_reasons_json": r_stmt.excluded.rejection_reasons_json,
            },
        )
        conn.execute(r_stmt)
