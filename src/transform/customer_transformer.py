"""Pandas transformation and validation for customer CSV records."""

from __future__ import annotations

import pandas as pd

from src.transform.validators import (
    TransformResult,
    ValidationAccumulator,
    clean_string_series,
    find_duplicate_mask,
    is_non_empty_string,
    parse_date_series,
    parse_utc_timestamp_series,
)

CLEAN_CUSTOMER_COLUMNS: list[str] = [
    "customer_id",
    "full_name",
    "email",
    "city",
    "country",
    "segment",
    "signup_date",
    "source_updated_at",
]


def _normalize_title_text(series: pd.Series) -> pd.Series:
    """Trim whitespace and title-case non-empty strings."""
    cleaned = clean_string_series(series)
    return cleaned.map(lambda v: v.title() if isinstance(v, str) and v else None)


def transform_customers(df: pd.DataFrame) -> TransformResult:
    """Clean, normalize, and validate customer records.

    Handles whitespace/case normalization, email lowercasing, date parsing,
    and deterministic duplicate customer_id detection.
    """
    raw_df = df.copy()
    input_count = len(raw_df)

    if input_count == 0:
        return TransformResult(
            source_name="customers",
            cleaned_df=pd.DataFrame(columns=CLEAN_CUSTOMER_COLUMNS),
            rejected_df=pd.DataFrame(),
            input_count=0,
            valid_count=0,
            rejected_count=0,
            rejection_summary={},
        )

    acc = ValidationAccumulator(raw_df.index)

    # 1. Required customer_id and full_name
    customer_id = clean_string_series(raw_df["customer_id"])
    acc.add_failure(~is_non_empty_string(raw_df["customer_id"]), "missing_customer_id")

    full_name = clean_string_series(raw_df["full_name"])
    acc.add_failure(~is_non_empty_string(raw_df["full_name"]), "missing_full_name")

    # 2. Email normalization (trim + lowercase) and validation
    email_trimmed = clean_string_series(raw_df["email"])
    email_missing = ~is_non_empty_string(raw_df["email"])
    acc.add_failure(email_missing, "missing_email")

    email_lower = email_trimmed.map(lambda v: v.lower() if isinstance(v, str) else None)
    invalid_email_format = (~email_missing) & (
        ~email_lower.fillna("").str.contains(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", regex=True)
    )
    acc.add_failure(invalid_email_format, "invalid_email_format")

    # 3. Standardized text fields
    city = _normalize_title_text(raw_df["city"])
    country = _normalize_title_text(raw_df["country"])
    segment = _normalize_title_text(raw_df["segment"])

    # 4. Signup date parsing
    signup_date, valid_signup_date = parse_date_series(raw_df["signup_date"])
    acc.add_failure(~valid_signup_date, "invalid_signup_date")

    # 5. Source updated_at timestamp (preserved without inventing if omitted)
    if "updated_at" in raw_df.columns:
        updated_raw = raw_df["updated_at"]
        updated_provided = is_non_empty_string(updated_raw)
        source_updated_at, valid_updated_at = parse_utc_timestamp_series(updated_raw)
        acc.add_failure(updated_provided & ~valid_updated_at, "invalid_updated_at")
    else:
        source_updated_at = pd.Series(pd.NaT, index=raw_df.index, dtype="datetime64[ns, UTC]")

    work_df = pd.DataFrame(
        {
            "customer_id": customer_id,
            "full_name": full_name,
            "email": email_lower,
            "city": city,
            "country": country,
            "segment": segment,
            "signup_date": signup_date,
            "source_updated_at": source_updated_at,
        },
        index=raw_df.index,
    )

    # 5. Deterministic duplicate customer_id detection among valid candidates
    dup_mask = find_duplicate_mask(
        work_df, subset=["customer_id"], candidate_mask=~acc.has_failures()
    )
    acc.add_failure(dup_mask, "duplicate_customer_id")

    failed_mask = acc.has_failures()
    cleaned_df = work_df.loc[~failed_mask, CLEAN_CUSTOMER_COLUMNS].copy().reset_index(drop=True)

    rejected_df = raw_df.loc[failed_mask].copy()
    if not rejected_df.empty:
        rejected_df["rejection_reasons"] = acc.reason_series().loc[failed_mask]
        rejected_df = rejected_df.reset_index(drop=True)

    return TransformResult(
        source_name="customers",
        cleaned_df=cleaned_df,
        rejected_df=rejected_df,
        input_count=input_count,
        valid_count=len(cleaned_df),
        rejected_count=len(rejected_df),
        rejection_summary=acc.summary(),
    )
