"""Quarantine writer for preserving rejected records with reasons and run metadata."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from config.settings import Settings, get_settings
from src.utils.logger import get_logger

logger = get_logger(__name__)


def quarantine_records(
    rejected_df: pd.DataFrame,
    source_name: str,
    run_id: str,
    rejected_dir: Path | None = None,
    settings: Settings | None = None,
) -> Path | None:
    """Write rejected records for a given source to data/rejected/<run_id>/.

    Preserves original source values alongside `source_name`, `rejection_reasons`,
    and `pipeline_run_id`. Never overwrites an existing run's quarantine file.
    """
    if rejected_df.empty:
        logger.info("No rejected records to quarantine for source '%s'.", source_name)
        return None

    cfg = settings or get_settings()
    base_dir = rejected_dir or cfg.rejected_data_dir
    run_dir = base_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    output_path = run_dir / f"{source_name}_rejected.csv"
    if output_path.exists():
        raise FileExistsError(
            f"Quarantine file already exists for run '{run_id}': {output_path}"
        )

    out_df = rejected_df.copy()
    if "source_row_number" in out_df.columns and "row_number" not in out_df.columns:
        out_df = out_df.rename(columns={"source_row_number": "row_number"})
    out_df["source_name"] = source_name
    out_df["pipeline_run_id"] = run_id

    out_df.to_csv(output_path, index=False)
    logger.warning(
        "Quarantined %d rejected '%s' records to %s",
        len(out_df),
        source_name,
        output_path,
    )
    return output_path
