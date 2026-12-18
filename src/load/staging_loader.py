"""Batch staging-table loaders for PipeCraft using SQLAlchemy 2.x Core."""

from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    delete,
    insert,
)
from sqlalchemy.engine import Connection

from src.utils.logger import get_logger

logger = get_logger(__name__)

_staging_meta = MetaData(schema="staging")

stg_products_table = Table(
    "stg_products",
    _staging_meta,
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("product_id", Integer, nullable=False),
    Column("title", String(255), nullable=False),
    Column("category", String(100), nullable=False),
    Column("brand", String(100), nullable=False),
    Column("sku", String(100)),
    Column("unit_price", Numeric(12, 2), nullable=False),
    Column("discount_percentage", Numeric(5, 2), nullable=False),
    Column("rating", Numeric(3, 2)),
    Column("stock", Integer, nullable=False),
    Column("availability_status", String(64)),
    Column("source_created_at", DateTime(timezone=True)),
    Column("source_updated_at", DateTime(timezone=True)),
)

stg_customers_table = Table(
    "stg_customers",
    _staging_meta,
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("customer_id", String(64), nullable=False),
    Column("full_name", String(255), nullable=False),
    Column("email", String(255), nullable=False),
    Column("city", String(100)),
    Column("country", String(100)),
    Column("segment", String(64)),
    Column("signup_date", Date),
    Column("source_updated_at", DateTime(timezone=True)),
)

stg_orders_table = Table(
    "stg_orders",
    _staging_meta,
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("order_id", String(64), nullable=False),
    Column("order_item_id", Integer, nullable=False),
    Column("customer_id", String(64), nullable=False),
    Column("product_id", Integer, nullable=False),
    Column("order_date", Date, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price", Numeric(12, 2), nullable=False),
    Column("discount_amount", Numeric(12, 2), nullable=False),
    Column("net_amount", Numeric(12, 2), nullable=False),
    Column("order_status", String(32), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


def dataframe_to_records(
    df: pd.DataFrame,
    columns: list[str],
    workspace_id: int | None = None,
    project_id: int | None = None,
) -> list[dict[str, Any]]:
    """Convert selected DataFrame columns into Python-native dicts for SQLAlchemy."""
    if df.empty:
        return []
    subset = df[columns].copy()
    records: list[dict[str, Any]] = []
    for row in subset.to_dict(orient="records"):
        clean_row: dict[str, Any] = {}
        if workspace_id is not None:
            clean_row["workspace_id"] = workspace_id
        if project_id is not None:
            clean_row["project_id"] = project_id
        for key, val in row.items():
            if pd.isna(val):
                clean_row[key] = None
            elif isinstance(val, pd.Timestamp):
                clean_row[key] = val.to_pydatetime()
            else:
                clean_row[key] = val
        records.append(clean_row)
    return records


def _load_single_staging_table(
    conn: Connection,
    table: Table,
    df: pd.DataFrame,
    data_columns: list[str],
    workspace_id: int,
    project_id: int,
) -> int:
    """Delete existing staging rows for (workspace_id, project_id) and batch-insert."""
    conn.execute(
        delete(table).where(
            table.c.workspace_id == workspace_id,
            table.c.project_id == project_id,
        )
    )
    records = dataframe_to_records(
        df, data_columns, workspace_id=workspace_id, project_id=project_id
    )
    if not records:
        logger.info(
            "Staging table %s cleared for (ws=%d, proj=%d); 0 rows to insert.",
            table.fullname,
            workspace_id,
            project_id,
        )
        return 0

    conn.execute(insert(table), records)
    logger.info(
        "Loaded %d rows into %s (ws=%d, proj=%d).",
        len(records),
        table.fullname,
        workspace_id,
        project_id,
    )
    return len(records)


def load_staging_tables(
    conn: Connection,
    products_df: pd.DataFrame,
    customers_df: pd.DataFrame,
    orders_df: pd.DataFrame,
    workspace_id: int = 1,
    project_id: int = 1,
    selected_sources: tuple[str, ...] = ("products", "customers", "orders"),
) -> dict[str, int]:
    """Refresh selected staging tables for a workspace/project inside the caller's tx."""
    products_count = (
        _load_single_staging_table(
            conn,
            stg_products_table,
            products_df,
            [c.name for c in stg_products_table.columns if c.name not in {"workspace_id", "project_id"}],
            workspace_id=workspace_id,
            project_id=project_id,
        )
        if "products" in selected_sources
        else 0
    )
    customers_count = (
        _load_single_staging_table(
            conn,
            stg_customers_table,
            customers_df,
            [c.name for c in stg_customers_table.columns if c.name not in {"workspace_id", "project_id"}],
            workspace_id=workspace_id,
            project_id=project_id,
        )
        if "customers" in selected_sources
        else 0
    )
    orders_count = (
        _load_single_staging_table(
            conn,
            stg_orders_table,
            orders_df,
            [c.name for c in stg_orders_table.columns if c.name not in {"workspace_id", "project_id"}],
            workspace_id=workspace_id,
            project_id=project_id,
        )
        if "orders" in selected_sources
        else 0
    )
    return {
        "products": products_count,
        "customers": customers_count,
        "orders": orders_count,
    }
