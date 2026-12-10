"""Reusable Pandas/NumPy validation helpers and transformation result structures."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class TransformResult:
    """Standardized output returned by every PipeCraft dataset transformer."""

    source_name: str
    cleaned_df: pd.DataFrame
    rejected_df: pd.DataFrame
    input_count: int
    valid_count: int
    rejected_count: int
    rejection_summary: dict[str, int]


class ValidationAccumulator:
    """Collects multiple validation failure reasons per row without short-circuiting."""

    def __init__(self, index: pd.Index) -> None:
        self._index = index
        self._reasons: dict[int | object, list[str]] = {idx: [] for idx in index}

    def add_failure(self, mask: pd.Series, reason: str) -> None:
        """Record `reason` for every row where `mask` is True."""
        aligned = mask.reindex(self._index, fill_value=False).fillna(False)
        for idx in self._index[aligned]:
            self._reasons[idx].append(reason)

    def has_failures(self) -> pd.Series:
        """Return a boolean Series (True = row has at least one failure)."""
        return pd.Series(
            [bool(self._reasons[idx]) for idx in self._index],
            index=self._index,
            dtype=bool,
        )

    def reason_series(self) -> pd.Series:
        """Return semicolon-joined rejection reasons per row."""
        return pd.Series(
            ["; ".join(self._reasons[idx]) for idx in self._index],
            index=self._index,
            dtype=object,
        )

    def summary(self) -> dict[str, int]:
        """Return total occurrence counts grouped by individual rejection reason."""
        counts: Counter[str] = Counter()
        for reasons in self._reasons.values():
            for reason in reasons:
                counts[reason] += 1
        return dict(sorted(counts.items()))


def clean_string_series(series: pd.Series) -> pd.Series:
    """Trim whitespace from non-null values while preserving missing values as None."""
    result = series.astype(object).where(series.notna(), None)
    return result.map(
        lambda val: val.strip() if isinstance(val, str) else (str(val).strip() if val is not None else None)
    )


def is_non_empty_string(series: pd.Series) -> pd.Series:
    """Return True where values are non-null and non-blank after stripping."""
    cleaned = clean_string_series(series)
    return cleaned.notna() & (cleaned != "")


def parse_integer_series(series: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Parse values into integers; return (numeric_series, is_valid_int_mask)."""
    numeric = pd.to_numeric(series, errors="coerce")
    is_finite = numeric.notna() & np.isfinite(numeric)
    is_whole = is_finite & ((numeric % 1) == 0)
    parsed = pd.Series(pd.NA, index=series.index, dtype="Int64")
    parsed.loc[is_whole] = numeric.loc[is_whole].astype("int64")
    return parsed, is_whole


def parse_float_series(series: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Parse values into finite floats; return (float_series, is_valid_float_mask)."""
    numeric = pd.to_numeric(series, errors="coerce")
    is_valid = numeric.notna() & np.isfinite(numeric)
    return numeric.astype(float), is_valid


def parse_date_series(series: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Parse values into datetime.date; return (date_series, is_valid_date_mask)."""
    parsed = pd.to_datetime(series, errors="coerce", format="mixed")
    is_valid = parsed.notna()
    dates = pd.Series(None, index=series.index, dtype=object)
    dates.loc[is_valid] = parsed.loc[is_valid].dt.date
    return dates, is_valid


def parse_utc_timestamp_series(series: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Parse values into UTC timestamps; return (timestamp_series, is_valid_mask)."""
    parsed = pd.to_datetime(series, errors="coerce", utc=True, format="mixed")
    return parsed, parsed.notna()


def find_duplicate_mask(
    df: pd.DataFrame,
    subset: list[str],
    candidate_mask: pd.Series,
) -> pd.Series:
    """Mark duplicate rows among `candidate_mask` rows, keeping first occurrence."""
    dup_mask = pd.Series(False, index=df.index, dtype=bool)
    eligible = df.loc[candidate_mask]
    if eligible.empty:
        return dup_mask
    duplicated = eligible.duplicated(subset=subset, keep="first")
    dup_mask.loc[duplicated.index] = duplicated
    return dup_mask


def build_rejected_dataframe(
    raw_df: pd.DataFrame,
    failed_mask: pd.Series,
    acc: ValidationAccumulator,
) -> pd.DataFrame:
    """Build rejected DataFrame preserving 1-based source data-record ordinals."""
    source_row_numbers = pd.Series(range(1, len(raw_df) + 1), index=raw_df.index, dtype="int64")
    rejected_df = raw_df.loc[failed_mask].copy()
    if not rejected_df.empty:
        rejected_df["source_row_number"] = source_row_numbers.loc[failed_mask].astype("int64")
        rejected_df["rejection_reasons"] = acc.reason_series().loc[failed_mask]
        rejected_df = rejected_df.reset_index(drop=True)
    return rejected_df
