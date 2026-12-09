"""Pandas transformation, validation, and referential integrity checks for orders."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.transform.validators import (
    TransformResult,
    ValidationAccumulator,
    clean_string_series,
    find_duplicate_mask,
    is_non_empty_string,
    parse_date_series,
    parse_float_series,
    parse_integer_series,
    parse_utc_timestamp_series,
)

CLEAN_ORDER_COLUMNS: list[str] = [
    "order_id",
    "order_item_id",
    "customer_id",
    "product_id",
    "order_date",
    "quantity",
    "unit_price",
    "discount_amount",
    "net_amount",
    "order_status",
    "updated_at",
]


def transform_orders(
    df: pd.DataFrame,
    valid_customer_ids: set[str] | None = None,
    valid_product_ids: set[int] | None = None,
) -> TransformResult:
    """Clean, normalize, and validate order line-item records.

    Preserves multiple distinct items per order, detects duplicate
    (order_id, order_item_id) combinations, and checks referential integrity
    against cleaned customer and product IDs when provided.
    """
    raw_df = df.copy()
    input_count = len(raw_df)

    if input_count == 0:
        return TransformResult(
            source_name="orders",
            cleaned_df=pd.DataFrame(columns=CLEAN_ORDER_COLUMNS),
            rejected_df=pd.DataFrame(),
            input_count=0,
            valid_count=0,
            rejected_count=0,
            rejection_summary={},
        )

    acc = ValidationAccumulator(raw_df.index)

    # 1. Identifiers
    order_id = clean_string_series(raw_df["order_id"])
    has_order_id = is_non_empty_string(raw_df["order_id"])
    acc.add_failure(~has_order_id, "missing_order_id")

    order_item_id, valid_item_id = parse_integer_series(raw_df["order_item_id"])
    acc.add_failure(
        ~valid_item_id | (order_item_id <= 0).fillna(True),
        "invalid_order_item_id",
    )

    customer_id = clean_string_series(raw_df["customer_id"])
    has_customer_id = is_non_empty_string(raw_df["customer_id"])
    acc.add_failure(~has_customer_id, "missing_customer_id")

    product_id, valid_product_id_int = parse_integer_series(raw_df["product_id"])
    bad_product_id = ~valid_product_id_int | (product_id <= 0).fillna(True)
    acc.add_failure(bad_product_id, "invalid_product_id")

    # 2. Dates & timestamps
    order_date, valid_order_date = parse_date_series(raw_df["order_date"])
    acc.add_failure(~valid_order_date, "invalid_order_date")

    updated_raw = raw_df["updated_at"] if "updated_at" in raw_df.columns else pd.Series(None, index=raw_df.index)
    updated_provided = is_non_empty_string(updated_raw)
    updated_at, valid_updated_at = parse_utc_timestamp_series(updated_raw)
    acc.add_failure(updated_provided & ~valid_updated_at, "invalid_updated_at")

    # Fallback updated_at to midnight UTC of order_date when omitted
    fallback_ts = pd.to_datetime(order_date, errors="coerce", utc=True)
    updated_at = updated_at.where(valid_updated_at, fallback_ts)

    # 3. Quantities, prices, discounts, net_amount
    quantity, valid_qty = parse_integer_series(raw_df["quantity"])
    acc.add_failure(~valid_qty | (quantity <= 0).fillna(True), "invalid_quantity")

    unit_price, valid_price = parse_float_series(raw_df["unit_price"])
    acc.add_failure(~valid_price | (unit_price < 0), "invalid_unit_price")

    discount_raw = raw_df["discount_amount"].where(raw_df["discount_amount"].notna(), 0.0)
    discount_amount, valid_discount = parse_float_series(discount_raw)
    acc.add_failure(~valid_discount | (discount_amount < 0), "invalid_discount_amount")

    gross_amount = quantity.astype(float) * unit_price
    net_amount = np.round(gross_amount - discount_amount, 2)
    negative_net = valid_qty & valid_price & valid_discount & (net_amount < 0)
    acc.add_failure(negative_net, "negative_net_amount")

    order_status = clean_string_series(raw_df["order_status"]).map(
        lambda v: v.lower() if isinstance(v, str) and v else "unknown"
    )

    # 4. Referential integrity checks
    if valid_customer_ids is not None:
        unknown_customer = has_customer_id & ~customer_id.isin(valid_customer_ids)
        acc.add_failure(unknown_customer, "unknown_customer_id")

    if valid_product_ids is not None:
        unknown_product = (~bad_product_id) & ~product_id.isin(valid_product_ids)
        acc.add_failure(unknown_product, "unknown_product_id")

    work_df = pd.DataFrame(
        {
            "order_id": order_id,
            "order_item_id": order_item_id,
            "customer_id": customer_id,
            "product_id": product_id,
            "order_date": order_date,
            "quantity": quantity,
            "unit_price": np.round(unit_price, 2),
            "discount_amount": np.round(discount_amount, 2),
            "net_amount": net_amount,
            "order_status": order_status,
            "updated_at": updated_at,
        },
        index=raw_df.index,
    )

    # 5. Deterministic duplicate (order_id, order_item_id) detection
    dup_mask = find_duplicate_mask(
        work_df,
        subset=["order_id", "order_item_id"],
        candidate_mask=~acc.has_failures(),
    )
    acc.add_failure(dup_mask, "duplicate_order_item")

    failed_mask = acc.has_failures()
    cleaned_df = work_df.loc[~failed_mask, CLEAN_ORDER_COLUMNS].copy()
    cleaned_df["order_item_id"] = cleaned_df["order_item_id"].astype("int64")
    cleaned_df["product_id"] = cleaned_df["product_id"].astype("int64")
    cleaned_df["quantity"] = cleaned_df["quantity"].astype("int64")
    cleaned_df = cleaned_df.reset_index(drop=True)

    rejected_df = raw_df.loc[failed_mask].copy()
    if not rejected_df.empty:
        rejected_df["rejection_reasons"] = acc.reason_series().loc[failed_mask]
        rejected_df = rejected_df.reset_index(drop=True)

    return TransformResult(
        source_name="orders",
        cleaned_df=cleaned_df,
        rejected_df=rejected_df,
        input_count=input_count,
        valid_count=len(cleaned_df),
        rejected_count=len(rejected_df),
        rejection_summary=acc.summary(),
    )
