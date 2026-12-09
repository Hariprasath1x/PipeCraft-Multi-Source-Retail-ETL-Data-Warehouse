"""CSV inspection, encoding handling, profiling, and canonical column mapping."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import Any

import pandas as pd

from backend.app.schemas.datasets import (
    CanonicalFieldSpec,
    ColumnProfile,
    DatasetType,
)

# Canonical retail data contract derived from src/transform/ and sql/ddl/
CANONICAL_CONTRACTS: dict[DatasetType, list[CanonicalFieldSpec]] = {
    "products": [
        CanonicalFieldSpec(field_name="product_id", required=True, expected_type="integer"),
        CanonicalFieldSpec(field_name="title", required=True, expected_type="string"),
        CanonicalFieldSpec(field_name="unit_price", required=True, expected_type="number"),
        CanonicalFieldSpec(field_name="stock", required=True, expected_type="integer"),
        CanonicalFieldSpec(field_name="category", required=False, expected_type="string"),
        CanonicalFieldSpec(field_name="brand", required=False, expected_type="string"),
        CanonicalFieldSpec(field_name="sku", required=False, expected_type="string"),
        CanonicalFieldSpec(field_name="discount_percentage", required=False, expected_type="number"),
        CanonicalFieldSpec(field_name="rating", required=False, expected_type="number"),
        CanonicalFieldSpec(field_name="availability_status", required=False, expected_type="string"),
        CanonicalFieldSpec(field_name="source_created_at", required=False, expected_type="timestamp"),
        CanonicalFieldSpec(field_name="source_updated_at", required=False, expected_type="timestamp"),
    ],
    "customers": [
        CanonicalFieldSpec(field_name="customer_id", required=True, expected_type="string"),
        CanonicalFieldSpec(field_name="full_name", required=True, expected_type="string"),
        CanonicalFieldSpec(field_name="email", required=True, expected_type="string"),
        CanonicalFieldSpec(field_name="signup_date", required=True, expected_type="date"),
        CanonicalFieldSpec(field_name="city", required=False, expected_type="string"),
        CanonicalFieldSpec(field_name="country", required=False, expected_type="string"),
        CanonicalFieldSpec(field_name="segment", required=False, expected_type="string"),
        CanonicalFieldSpec(field_name="updated_at", required=False, expected_type="timestamp"),
    ],
    "orders": [
        CanonicalFieldSpec(field_name="order_id", required=True, expected_type="string"),
        CanonicalFieldSpec(field_name="order_item_id", required=True, expected_type="integer"),
        CanonicalFieldSpec(field_name="customer_id", required=True, expected_type="string"),
        CanonicalFieldSpec(field_name="product_id", required=True, expected_type="integer"),
        CanonicalFieldSpec(field_name="order_date", required=True, expected_type="date"),
        CanonicalFieldSpec(field_name="quantity", required=True, expected_type="integer"),
        CanonicalFieldSpec(field_name="unit_price", required=True, expected_type="number"),
        CanonicalFieldSpec(field_name="discount_amount", required=False, expected_type="number"),
        CanonicalFieldSpec(field_name="order_status", required=False, expected_type="string"),
        CanonicalFieldSpec(field_name="updated_at", required=False, expected_type="timestamp"),
    ],
}

# Unambiguous normalized aliases (lowercase, underscores)
FIELD_ALIASES: dict[str, set[str]] = {
    "product_id": {"product_id", "id"},
    "unit_price": {"unit_price", "price"},
    "discount_percentage": {"discount_percentage", "discountpercentage"},
    "availability_status": {"availability_status", "availabilitystatus"},
    "source_updated_at": {"source_updated_at", "updated_at"},
}


class CSVInspectionError(ValueError):
    """Raised when an uploaded CSV file fails format, encoding, or emptiness checks."""


@dataclass(frozen=True)
class CSVInspectionResult:
    row_count: int
    detected_columns: list[ColumnProfile]
    duplicate_columns: list[str]
    sample_records: list[dict[str, Any]]
    suggested_mapping: dict[str, str]


def _decode_csv_bytes(raw_bytes: bytes) -> str:
    """Decode CSV bytes supporting UTF-8 (with BOM) and Latin-1 fallback."""
    if not raw_bytes or not raw_bytes.strip():
        raise CSVInspectionError("Uploaded CSV file is empty.")
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise CSVInspectionError("Unable to decode CSV file using UTF-8 or Latin-1.")


def _detect_duplicate_headers(text: str) -> list[str]:
    """Read the raw CSV header row to detect duplicate column names."""
    reader = csv.reader(io.StringIO(text))
    try:
        headers = next(reader)
    except StopIteration as exc:
        raise CSVInspectionError("Uploaded CSV file has no header row.") from exc

    seen: set[str] = set()
    duplicates: list[str] = []
    for raw_col in headers:
        col = raw_col.strip()
        if col in seen and col not in duplicates:
            duplicates.append(col)
        seen.add(col)
    return duplicates


def _infer_series_type(series: pd.Series) -> str:
    """Infer a human-readable column type without mutating values."""
    non_null = series.dropna()
    if non_null.empty:
        return "empty"
    if pd.api.types.is_integer_dtype(series):
        return "integer"
    if pd.api.types.is_float_dtype(series):
        return "number"
    if pd.api.types.is_bool_dtype(series):
        return "boolean"
    # Check if string values parse cleanly as numbers or dates
    as_num = pd.to_numeric(non_null, errors="coerce")
    if as_num.notna().all():
        return "integer" if (as_num % 1 == 0).all() else "number"
    as_dt = pd.to_datetime(non_null, errors="coerce", format="mixed")
    if as_dt.notna().all():
        return "date/timestamp"
    return "string"


def suggest_column_mapping(
    dataset_type: DatasetType,
    uploaded_columns: list[str],
) -> dict[str, str]:
    """Return unambiguous automatic mapping suggestions; never guesses ambiguous matches."""
    normalized_lookup: dict[str, list[str]] = {}
    for col in uploaded_columns:
        norm = col.strip().lower().replace(" ", "_")
        normalized_lookup.setdefault(norm, []).append(col)

    suggestions: dict[str, str] = {}
    for spec in CANONICAL_CONTRACTS[dataset_type]:
        aliases = FIELD_ALIASES.get(spec.field_name, {spec.field_name})
        matches: list[str] = []
        for alias in aliases:
            matches.extend(normalized_lookup.get(alias, []))
        # Only suggest when there is exactly one unambiguous matching column
        unique_matches = list(dict.fromkeys(matches))
        if len(unique_matches) == 1:
            suggestions[spec.field_name] = unique_matches[0]
    return suggestions


def inspect_csv_bytes(
    raw_bytes: bytes,
    dataset_type: DatasetType,
    sample_limit: int = 10,
) -> CSVInspectionResult:
    """Validate, profile, and sample an uploaded CSV byte payload."""
    text = _decode_csv_bytes(raw_bytes)
    duplicate_columns = _detect_duplicate_headers(text)

    try:
        df = pd.read_csv(io.StringIO(text))
    except Exception as exc:
        raise CSVInspectionError(f"Malformed CSV content: {exc}") from exc

    if df.empty:
        raise CSVInspectionError("Uploaded CSV contains headers but 0 data rows.")

    profiles: list[ColumnProfile] = []
    for col in df.columns:
        series = df[col]
        blank_mask = series.isna() | (series.astype(str).str.strip() == "")
        profiles.append(
            ColumnProfile(
                name=str(col),
                detected_type=_infer_series_type(series),
                empty_count=int(blank_mask.sum()),
            )
        )

    sample_df = df.head(sample_limit).where(pd.notna(df.head(sample_limit)), None)
    sample_records = sample_df.to_dict(orient="records")
    suggested = suggest_column_mapping(dataset_type, [p.name for p in profiles])

    return CSVInspectionResult(
        row_count=len(df),
        detected_columns=profiles,
        duplicate_columns=duplicate_columns,
        sample_records=sample_records,
        suggested_mapping=suggested,
    )


def validate_column_mapping(
    dataset_type: DatasetType,
    uploaded_columns: list[str],
    mapping: dict[str, str],
) -> tuple[list[str], list[str]]:
    """Validate a user-submitted mapping against the canonical contract.

    Returns (missing_required_fields, warnings). Raises ValueError on invalid columns.
    """
    valid_source_cols = set(uploaded_columns)
    contract = CANONICAL_CONTRACTS[dataset_type]
    valid_targets = {spec.field_name for spec in contract}

    unknown_targets = [target for target in mapping if target not in valid_targets]
    if unknown_targets:
        raise ValueError(f"Unknown canonical target field(s): {unknown_targets}")

    missing_sources = [src for src in mapping.values() if src not in valid_source_cols]
    if missing_sources:
        raise ValueError(f"Mapped source column(s) do not exist in CSV: {missing_sources}")

    used_sources = list(mapping.values())
    if len(used_sources) != len(set(used_sources)):
        raise ValueError("One uploaded CSV column cannot be mapped to multiple canonical fields.")

    missing_required = [
        spec.field_name
        for spec in contract
        if spec.required and not mapping.get(spec.field_name)
    ]

    warnings: list[str] = []
    unmapped_optional = [
        spec.field_name
        for spec in contract
        if not spec.required and not mapping.get(spec.field_name)
    ]
    if unmapped_optional:
        warnings.append(
            f"Optional fields left unmapped (defaults will apply): {', '.join(unmapped_optional)}"
        )

    return missing_required, warnings
