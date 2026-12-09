"""Backward-compatible CLI orchestration wrapper delegating to the shared ETL service."""

from __future__ import annotations

from pathlib import Path

from config.settings import Settings
from src.services.etl_service import (
    ETLExecutionRequest,
    ETLRunSummary,
    RunMode,
    execute_etl_batch,
)

# Preserve PipelineRunSummary symbol for existing callers and tests
PipelineRunSummary = ETLRunSummary


def run_pipeline(
    mode: RunMode = "incremental",
    use_test_db: bool = False,
    settings: Settings | None = None,
    customers_csv_path: Path | None = None,
    orders_csv_path: Path | None = None,
) -> PipelineRunSummary:
    """Execute the CLI ETL pipeline using default workspace/project (1, 1)."""
    request = ETLExecutionRequest(
        workspace_id=1,
        project_id=1,
        mode=mode,
        owner_type="cli",
        use_test_db=use_test_db,
        settings=settings,
        customers_csv_path=customers_csv_path,
        orders_csv_path=orders_csv_path,
    )
    return execute_etl_batch(request)
