"""CSV dataset extractor with schema header validation and raw snapshot preservation."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from config.settings import Settings, get_settings
from src.utils.logger import get_logger, log_exception

logger = get_logger(__name__)

REQUIRED_CUSTOMER_COLUMNS: tuple[str, ...] = (
    "customer_id",
    "full_name",
    "email",
    "city",
    "country",
    "segment",
    "signup_date",
)

REQUIRED_ORDER_COLUMNS: tuple[str, ...] = (
    "order_id",
    "order_item_id",
    "customer_id",
    "product_id",
    "order_date",
    "quantity",
    "unit_price",
    "discount_amount",
    "order_status",
    "updated_at",
)


class CSVExtractionError(RuntimeError):
    """Raised when a source CSV file is missing, unreadable, or lacks required columns."""


@dataclass(frozen=True)
class CSVExtractionResult:
    """Result container for a CSV extraction run."""

    dataframe: pd.DataFrame
    snapshot_path: Path
    row_count: int


def extract_csv(
    source_path: Path,
    required_columns: tuple[str, ...],
    dataset_name: str,
    raw_dir: Path | None = None,
    settings: Settings | None = None,
) -> CSVExtractionResult:
    """Read a CSV file, validate required columns, and preserve a raw snapshot."""
    cfg = settings or get_settings()
    target_raw_dir = raw_dir or cfg.raw_data_dir

    if not source_path.exists():
        msg = f"Source CSV file not found: {source_path}"
        logger.error(msg)
        raise CSVExtractionError(msg)

    try:
        df = pd.read_csv(source_path)
    except Exception as exc:
        log_exception(logger, f"Failed to read CSV file {source_path}", exc)
        raise CSVExtractionError(f"Failed to read CSV {source_path}: {exc}") from exc

    missing_cols = [col for col in required_columns if col not in df.columns]
    if missing_cols:
        msg = (
            f"CSV '{dataset_name}' is missing required columns: "
            f"{', '.join(missing_cols)}"
        )
        logger.error(msg)
        raise CSVExtractionError(msg)

    target_raw_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    snapshot_path = target_raw_dir / f"{dataset_name}_{timestamp}.csv"
    shutil.copy2(source_path, snapshot_path)

    logger.info(
        "Extracted %d rows from %s; raw snapshot saved to %s",
        len(df),
        source_path,
        snapshot_path,
    )
    return CSVExtractionResult(
        dataframe=df,
        snapshot_path=snapshot_path,
        row_count=len(df),
    )


def extract_customers_csv(
    source_path: Path | None = None,
    raw_dir: Path | None = None,
    settings: Settings | None = None,
) -> CSVExtractionResult:
    """Extract customer records from CSV and preserve a raw snapshot."""
    cfg = settings or get_settings()
    path = source_path or (cfg.sample_data_dir / "customers.csv")
    return extract_csv(
        source_path=path,
        required_columns=REQUIRED_CUSTOMER_COLUMNS,
        dataset_name="customers",
        raw_dir=raw_dir,
        settings=cfg,
    )


def extract_orders_csv(
    source_path: Path | None = None,
    raw_dir: Path | None = None,
    settings: Settings | None = None,
) -> CSVExtractionResult:
    """Extract order item records from CSV and preserve a raw snapshot."""
    cfg = settings or get_settings()
    path = source_path or (cfg.sample_data_dir / "orders.csv")
    return extract_csv(
        source_path=path,
        required_columns=REQUIRED_ORDER_COLUMNS,
        dataset_name="orders",
        raw_dir=raw_dir,
        settings=cfg,
    )
