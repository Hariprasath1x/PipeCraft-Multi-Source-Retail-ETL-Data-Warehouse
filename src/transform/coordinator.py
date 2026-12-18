"""Coordinator for ordered transformation, referential validation, and quarantine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd

from config.settings import Settings, get_settings
from src.transform.customer_transformer import transform_customers
from src.transform.order_transformer import transform_orders
from src.transform.product_transformer import transform_products
from src.transform.quarantine import quarantine_records
from src.transform.validators import TransformResult
from src.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class TransformationBatchResult:
    """Aggregated results for a complete multi-source transformation batch."""

    run_id: str
    products: TransformResult
    customers: TransformResult
    orders: TransformResult
    quarantine_paths: dict[str, Path | None]


def generate_run_id() -> str:
    """Generate a unique, sortable pipeline run identifier."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"run_{ts}_{uuid4().hex[:6]}"


def run_transformations(
    raw_products: list[dict[str, Any]] | pd.DataFrame,
    raw_customers_df: pd.DataFrame,
    raw_orders_df: pd.DataFrame,
    run_id: str | None = None,
    rejected_dir: Path | None = None,
    settings: Settings | None = None,
    selected_sources: tuple[str, ...] = ("products", "customers", "orders"),
    valid_customer_ids: set[Any] | None = None,
    valid_product_ids: set[Any] | None = None,
) -> TransformationBatchResult:
    """Execute transformations in dependency order and quarantine rejected rows.

    Order:
    1. Products
    2. Customers
    3. Orders (validated against cleaned customer_id and product_id sets)
    """
    cfg = settings or get_settings()
    resolved_run_id = run_id or generate_run_id()

    logger.info("Starting transformation batch '%s' (sources=%s)", resolved_run_id, selected_sources)

    if "products" in selected_sources:
        product_result = transform_products(raw_products)
        resolved_product_ids = set(product_result.cleaned_df["product_id"].tolist())
    else:
        product_result = TransformResult(
            source_name="products",
            cleaned_df=pd.DataFrame(),
            rejected_df=pd.DataFrame(),
            input_count=0,
            valid_count=0,
            rejected_count=0,
            rejection_summary={},
        )
        resolved_product_ids = valid_product_ids if valid_product_ids is not None else set()

    if "customers" in selected_sources:
        customer_result = transform_customers(raw_customers_df)
        resolved_customer_ids = set(customer_result.cleaned_df["customer_id"].tolist())
    else:
        customer_result = TransformResult(
            source_name="customers",
            cleaned_df=pd.DataFrame(),
            rejected_df=pd.DataFrame(),
            input_count=0,
            valid_count=0,
            rejected_count=0,
            rejection_summary={},
        )
        resolved_customer_ids = valid_customer_ids if valid_customer_ids is not None else set()

    if "orders" in selected_sources:
        order_result = transform_orders(
            raw_orders_df,
            valid_customer_ids=resolved_customer_ids,
            valid_product_ids=resolved_product_ids,
        )
    else:
        order_result = TransformResult(
            source_name="orders",
            cleaned_df=pd.DataFrame(),
            rejected_df=pd.DataFrame(),
            input_count=0,
            valid_count=0,
            rejected_count=0,
            rejection_summary={},
        )

    quarantine_paths: dict[str, Path | None] = {}
    for result in (product_result, customer_result, order_result):
        if result.source_name not in selected_sources:
            quarantine_paths[result.source_name] = None
            continue
        quarantine_paths[result.source_name] = quarantine_records(
            rejected_df=result.rejected_df,
            source_name=result.source_name,
            run_id=resolved_run_id,
            rejected_dir=rejected_dir,
            settings=cfg,
        )
        logger.info(
            "Transform [%s]: input=%d, valid=%d, rejected=%d, summary=%s",
            result.source_name,
            result.input_count,
            result.valid_count,
            result.rejected_count,
            result.rejection_summary,
        )

    return TransformationBatchResult(
        run_id=resolved_run_id,
        products=product_result,
        customers=customer_result,
        orders=order_result,
        quarantine_paths=quarantine_paths,
    )
