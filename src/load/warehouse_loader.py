"""Star-schema warehouse loaders with workspace-scoped upserts and FK resolution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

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
    func,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection

from src.load.staging_loader import dataframe_to_records
from src.utils.logger import get_logger

logger = get_logger(__name__)

_warehouse_meta = MetaData(schema="warehouse")

dim_products_table = Table(
    "dim_products",
    _warehouse_meta,
    Column("product_key", Integer, primary_key=True, autoincrement=True),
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
    Column("loaded_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

dim_customers_table = Table(
    "dim_customers",
    _warehouse_meta,
    Column("customer_key", Integer, primary_key=True, autoincrement=True),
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
    Column("loaded_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

fact_sales_table = Table(
    "fact_sales",
    _warehouse_meta,
    Column("sales_key", Integer, primary_key=True, autoincrement=True),
    Column("workspace_id", BigInteger, nullable=False),
    Column("project_id", BigInteger, nullable=False),
    Column("order_id", String(64), nullable=False),
    Column("order_item_id", Integer, nullable=False),
    Column("product_key", Integer, nullable=False),
    Column("customer_key", Integer, nullable=False),
    Column("order_date", Date, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price", Numeric(12, 2), nullable=False),
    Column("discount_amount", Numeric(12, 2), nullable=False),
    Column("net_amount", Numeric(12, 2), nullable=False),
    Column("order_status", String(32), nullable=False),
    Column("source_updated_at", DateTime(timezone=True)),
    Column("loaded_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


class WarehouseLoadError(RuntimeError):
    """Raised when warehouse dimension lookup or fact loading fails."""


@dataclass(frozen=True)
class WarehouseLoadResult:
    """Summary of records upserted into warehouse dimension and fact tables."""

    products_upserted: int
    customers_upserted: int
    facts_upserted: int


def filter_incremental_records(
    df: pd.DataFrame,
    timestamp_col: str,
    watermark: datetime | None,
) -> pd.DataFrame:
    """Filter records at or after `watermark` (inclusive >= for tie safety)."""
    if df.empty or watermark is None or timestamp_col not in df.columns:
        return df.copy()

    ts_series = pd.to_datetime(df[timestamp_col], utc=True, errors="coerce")
    wm_utc = pd.Timestamp(watermark)
    if wm_utc.tzinfo is None:
        wm_utc = wm_utc.tz_localize("UTC")
    else:
        wm_utc = wm_utc.tz_convert("UTC")

    mask = ts_series.isna() | (ts_series >= wm_utc)
    return df.loc[mask].copy().reset_index(drop=True)


def max_source_timestamp(df: pd.DataFrame, timestamp_col: str) -> datetime | None:
    """Return the maximum non-null UTC timestamp in `timestamp_col`, or None."""
    if df.empty or timestamp_col not in df.columns:
        return None
    ts_series = pd.to_datetime(df[timestamp_col], utc=True, errors="coerce").dropna()
    if ts_series.empty:
        return None
    return ts_series.max().to_pydatetime()


def upsert_dim_products(
    conn: Connection,
    products_df: pd.DataFrame,
    workspace_id: int = 1,
    project_id: int = 1,
) -> int:
    """Idempotently upsert product dimension rows scoped by (workspace_id, project_id)."""
    cols = [
        "product_id",
        "title",
        "category",
        "brand",
        "sku",
        "unit_price",
        "discount_percentage",
        "rating",
        "stock",
        "availability_status",
        "source_created_at",
        "source_updated_at",
    ]
    records = dataframe_to_records(
        products_df, cols, workspace_id=workspace_id, project_id=project_id
    )
    if not records:
        return 0

    stmt = pg_insert(dim_products_table).values(records)
    stmt = stmt.on_conflict_do_update(
        index_elements=[
            dim_products_table.c.workspace_id,
            dim_products_table.c.project_id,
            dim_products_table.c.product_id,
        ],
        set_={
            "title": stmt.excluded.title,
            "category": stmt.excluded.category,
            "brand": stmt.excluded.brand,
            "sku": stmt.excluded.sku,
            "unit_price": stmt.excluded.unit_price,
            "discount_percentage": stmt.excluded.discount_percentage,
            "rating": stmt.excluded.rating,
            "stock": stmt.excluded.stock,
            "availability_status": stmt.excluded.availability_status,
            "source_created_at": stmt.excluded.source_created_at,
            "source_updated_at": stmt.excluded.source_updated_at,
            "updated_at": func.now(),
        },
    )
    conn.execute(stmt)
    logger.info(
        "Upserted %d rows into warehouse.dim_products (ws=%d, proj=%d).",
        len(records),
        workspace_id,
        project_id,
    )
    return len(records)


def upsert_dim_customers(
    conn: Connection,
    customers_df: pd.DataFrame,
    workspace_id: int = 1,
    project_id: int = 1,
) -> int:
    """Idempotently upsert customer dimension rows scoped by (workspace_id, project_id)."""
    cols = [
        "customer_id",
        "full_name",
        "email",
        "city",
        "country",
        "segment",
        "signup_date",
        "source_updated_at",
    ]
    records = dataframe_to_records(
        customers_df, cols, workspace_id=workspace_id, project_id=project_id
    )
    if not records:
        return 0

    stmt = pg_insert(dim_customers_table).values(records)
    stmt = stmt.on_conflict_do_update(
        index_elements=[
            dim_customers_table.c.workspace_id,
            dim_customers_table.c.project_id,
            dim_customers_table.c.customer_id,
        ],
        set_={
            "full_name": stmt.excluded.full_name,
            "email": stmt.excluded.email,
            "city": stmt.excluded.city,
            "country": stmt.excluded.country,
            "segment": stmt.excluded.segment,
            "signup_date": stmt.excluded.signup_date,
            "source_updated_at": stmt.excluded.source_updated_at,
            "updated_at": func.now(),
        },
    )
    conn.execute(stmt)
    logger.info(
        "Upserted %d rows into warehouse.dim_customers (ws=%d, proj=%d).",
        len(records),
        workspace_id,
        project_id,
    )
    return len(records)


def _resolve_surrogate_keys(
    conn: Connection,
    orders_df: pd.DataFrame,
    workspace_id: int = 1,
    project_id: int = 1,
) -> pd.DataFrame:
    """Resolve natural product_id and customer_id scoped strictly to (workspace_id, project_id)."""
    if orders_df.empty:
        return orders_df.copy()

    product_ids = sorted({int(pid) for pid in orders_df["product_id"].tolist()})
    customer_ids = sorted({str(cid) for cid in orders_df["customer_id"].tolist()})

    prod_rows = conn.execute(
        select(dim_products_table.c.product_id, dim_products_table.c.product_key).where(
            dim_products_table.c.workspace_id == workspace_id,
            dim_products_table.c.project_id == project_id,
            dim_products_table.c.product_id.in_(product_ids),
        )
    ).all()
    product_key_map = {int(pid): int(pkey) for pid, pkey in prod_rows}

    cust_rows = conn.execute(
        select(dim_customers_table.c.customer_id, dim_customers_table.c.customer_key).where(
            dim_customers_table.c.workspace_id == workspace_id,
            dim_customers_table.c.project_id == project_id,
            dim_customers_table.c.customer_id.in_(customer_ids),
        )
    ).all()
    customer_key_map = {str(cid): int(ckey) for cid, ckey in cust_rows}

    resolved = orders_df.copy()
    resolved["product_key"] = resolved["product_id"].map(product_key_map)
    resolved["customer_key"] = resolved["customer_id"].map(customer_key_map)

    missing_products = resolved.loc[resolved["product_key"].isna(), "product_id"].unique().tolist()
    if missing_products:
        raise WarehouseLoadError(
            f"Cannot resolve product_key for product_id(s) {missing_products} "
            f"in (ws={workspace_id}, proj={project_id})."
        )

    missing_customers = resolved.loc[resolved["customer_key"].isna(), "customer_id"].unique().tolist()
    if missing_customers:
        raise WarehouseLoadError(
            f"Cannot resolve customer_key for customer_id(s) {missing_customers} "
            f"in (ws={workspace_id}, proj={project_id})."
        )

    resolved["product_key"] = resolved["product_key"].astype("int64")
    resolved["customer_key"] = resolved["customer_key"].astype("int64")
    resolved["source_updated_at"] = resolved["updated_at"]
    return resolved


def upsert_fact_sales(
    conn: Connection,
    orders_df: pd.DataFrame,
    workspace_id: int = 1,
    project_id: int = 1,
) -> int:
    """Resolve dimension surrogate keys and upsert fact_sales scoped to (workspace_id, project_id)."""
    if orders_df.empty:
        return 0

    resolved_df = _resolve_surrogate_keys(
        conn, orders_df, workspace_id=workspace_id, project_id=project_id
    )
    cols = [
        "order_id",
        "order_item_id",
        "product_key",
        "customer_key",
        "order_date",
        "quantity",
        "unit_price",
        "discount_amount",
        "net_amount",
        "order_status",
        "source_updated_at",
    ]
    records = dataframe_to_records(
        resolved_df, cols, workspace_id=workspace_id, project_id=project_id
    )

    stmt = pg_insert(fact_sales_table).values(records)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_fact_sales_ws_proj_order_item",
        set_={
            "product_key": stmt.excluded.product_key,
            "customer_key": stmt.excluded.customer_key,
            "order_date": stmt.excluded.order_date,
            "quantity": stmt.excluded.quantity,
            "unit_price": stmt.excluded.unit_price,
            "discount_amount": stmt.excluded.discount_amount,
            "net_amount": stmt.excluded.net_amount,
            "order_status": stmt.excluded.order_status,
            "source_updated_at": stmt.excluded.source_updated_at,
            "updated_at": func.now(),
        },
    )
    conn.execute(stmt)
    logger.info(
        "Upserted %d rows into warehouse.fact_sales (ws=%d, proj=%d).",
        len(records),
        workspace_id,
        project_id,
    )
    return len(records)


def load_warehouse(
    conn: Connection,
    products_df: pd.DataFrame,
    customers_df: pd.DataFrame,
    orders_df: pd.DataFrame,
    workspace_id: int = 1,
    project_id: int = 1,
) -> WarehouseLoadResult:
    """Execute ordered star-schema warehouse loading inside a single transaction."""
    products_upserted = upsert_dim_products(
        conn, products_df, workspace_id=workspace_id, project_id=project_id
    )
    customers_upserted = upsert_dim_customers(
        conn, customers_df, workspace_id=workspace_id, project_id=project_id
    )
    facts_upserted = upsert_fact_sales(
        conn, orders_df, workspace_id=workspace_id, project_id=project_id
    )
    return WarehouseLoadResult(
        products_upserted=products_upserted,
        customers_upserted=customers_upserted,
        facts_upserted=facts_upserted,
    )
