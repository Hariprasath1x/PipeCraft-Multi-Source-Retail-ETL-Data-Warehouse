"""Pandas transformation and validation for DummyJSON product records."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from src.transform.validators import (
    TransformResult,
    ValidationAccumulator,
    clean_string_series,
    find_duplicate_mask,
    is_non_empty_string,
    parse_float_series,
    parse_integer_series,
    parse_utc_timestamp_series,
)

CLEAN_PRODUCT_COLUMNS: list[str] = [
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


def _extract_meta_timestamps(raw_df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Extract nested meta.createdAt and meta.updatedAt if present."""
    if "meta" in raw_df.columns:
        created_raw = raw_df["meta"].map(
            lambda m: m.get("createdAt") if isinstance(m, dict) else None
        )
        updated_raw = raw_df["meta"].map(
            lambda m: m.get("updatedAt") if isinstance(m, dict) else None
        )
    else:
        created_raw = raw_df.get("source_created_at", pd.Series(None, index=raw_df.index))
        updated_raw = raw_df.get("source_updated_at", pd.Series(None, index=raw_df.index))
    return created_raw, updated_raw


def transform_products(
    records: list[dict[str, Any]] | pd.DataFrame,
) -> TransformResult:
    """Clean, normalize, and validate extracted product records.

    Returns a TransformResult with staging-ready `cleaned_df` and `rejected_df`
    preserving original source values and rejection reasons.
    """
    raw_df = pd.DataFrame(records) if not isinstance(records, pd.DataFrame) else records.copy()
    input_count = len(raw_df)

    if input_count == 0:
        return TransformResult(
            source_name="products",
            cleaned_df=pd.DataFrame(columns=CLEAN_PRODUCT_COLUMNS),
            rejected_df=pd.DataFrame(),
            input_count=0,
            valid_count=0,
            rejected_count=0,
            rejection_summary={},
        )

    acc = ValidationAccumulator(raw_df.index)

    # 1. Product ID (required positive integer)
    raw_id = raw_df["id"] if "id" in raw_df.columns else pd.Series(None, index=raw_df.index)
    product_id, valid_id_int = parse_integer_series(raw_id)
    acc.add_failure(~valid_id_int | (product_id <= 0).fillna(True), "invalid_product_id")

    # 2. Title (required non-empty string)
    raw_title = raw_df["title"] if "title" in raw_df.columns else pd.Series(None, index=raw_df.index)
    title = clean_string_series(raw_title)
    acc.add_failure(~is_non_empty_string(raw_title), "missing_title")

    # 3. Text fields with safe defaults
    raw_category = raw_df["category"] if "category" in raw_df.columns else pd.Series(None, index=raw_df.index)
    category = clean_string_series(raw_category).map(
        lambda v: v.lower() if isinstance(v, str) and v else "uncategorized"
    )

    raw_brand = raw_df["brand"] if "brand" in raw_df.columns else pd.Series(None, index=raw_df.index)
    brand = clean_string_series(raw_brand).map(
        lambda v: v if isinstance(v, str) and v else "Generic"
    )

    raw_sku = raw_df["sku"] if "sku" in raw_df.columns else pd.Series(None, index=raw_df.index)
    sku = clean_string_series(raw_sku).map(
        lambda v: v if isinstance(v, str) and v else None
    )

    raw_avail = (
        raw_df["availabilityStatus"]
        if "availabilityStatus" in raw_df.columns
        else pd.Series(None, index=raw_df.index)
    )
    availability_status = clean_string_series(raw_avail).map(
        lambda v: v if isinstance(v, str) and v else "Unknown"
    )

    # 4. Numeric validations: unit_price, discount_percentage, rating, stock
    raw_price = raw_df["price"] if "price" in raw_df.columns else pd.Series(None, index=raw_df.index)
    unit_price, valid_price = parse_float_series(raw_price)
    acc.add_failure(~valid_price | (unit_price < 0), "invalid_unit_price")

    raw_discount = (
        raw_df["discountPercentage"]
        if "discountPercentage" in raw_df.columns
        else pd.Series(0.0, index=raw_df.index)
    )
    discount_filled = raw_discount.where(raw_discount.notna(), 0.0)
    discount_pct, valid_discount = parse_float_series(discount_filled)
    acc.add_failure(
        ~valid_discount | (discount_pct < 0) | (discount_pct > 100),
        "invalid_discount_percentage",
    )

    raw_rating = raw_df["rating"] if "rating" in raw_df.columns else pd.Series(None, index=raw_df.index)
    rating_provided = raw_rating.notna() & (clean_string_series(raw_rating) != "")
    rating, valid_rating = parse_float_series(raw_rating)
    bad_rating = rating_provided & (~valid_rating | (rating < 0) | (rating > 5))
    acc.add_failure(bad_rating, "invalid_rating")

    raw_stock = raw_df["stock"] if "stock" in raw_df.columns else pd.Series(None, index=raw_df.index)
    stock, valid_stock = parse_integer_series(raw_stock)
    acc.add_failure(~valid_stock | (stock < 0).fillna(True), "invalid_stock")

    # 5. Source timestamps
    created_raw, updated_raw = _extract_meta_timestamps(raw_df)
    source_created_at, _ = parse_utc_timestamp_series(created_raw)
    source_updated_at, _ = parse_utc_timestamp_series(updated_raw)

    # Build cleaned candidate DataFrame
    work_df = pd.DataFrame(
        {
            "product_id": product_id,
            "title": title,
            "category": category,
            "brand": brand,
            "sku": sku,
            "unit_price": np.round(unit_price, 2),
            "discount_percentage": np.round(discount_pct, 2),
            "rating": np.where(rating_provided & valid_rating, np.round(rating, 2), np.nan),
            "stock": stock,
            "availability_status": availability_status,
            "source_created_at": source_created_at,
            "source_updated_at": source_updated_at,
        },
        index=raw_df.index,
    )

    # 6. Duplicate detection among valid candidates
    dup_mask = find_duplicate_mask(
        work_df, subset=["product_id"], candidate_mask=~acc.has_failures()
    )
    acc.add_failure(dup_mask, "duplicate_product_id")

    failed_mask = acc.has_failures()
    cleaned_df = work_df.loc[~failed_mask, CLEAN_PRODUCT_COLUMNS].copy()
    cleaned_df["product_id"] = cleaned_df["product_id"].astype("int64")
    cleaned_df["stock"] = cleaned_df["stock"].astype("int64")
    cleaned_df = cleaned_df.reset_index(drop=True)

    rejected_df = raw_df.loc[failed_mask].copy()
    if not rejected_df.empty:
        rejected_df["rejection_reasons"] = acc.reason_series().loc[failed_mask]
        rejected_df = rejected_df.reset_index(drop=True)

    return TransformResult(
        source_name="products",
        cleaned_df=cleaned_df,
        rejected_df=rejected_df,
        input_count=input_count,
        valid_count=len(cleaned_df),
        rejected_count=len(rejected_df),
        rejection_summary=acc.summary(),
    )
