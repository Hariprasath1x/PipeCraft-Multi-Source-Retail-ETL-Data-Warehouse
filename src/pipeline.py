"""Central ETL pipeline orchestration for PipeCraft."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from config.settings import Settings, get_settings
from src.db.connection import get_engine
from src.extract.api_extractor import extract_products
from src.extract.csv_extractor import extract_customers_csv, extract_orders_csv
from src.load.metadata_loader import (
    complete_pipeline_run,
    get_watermark,
    start_pipeline_run,
    upsert_watermark,
)
from src.load.staging_loader import load_staging_tables
from src.load.warehouse_loader import (
    filter_incremental_records,
    load_warehouse,
    max_source_timestamp,
)
from src.transform.coordinator import generate_run_id, run_transformations
from src.utils.logger import get_logger, log_exception

logger = get_logger(__name__)

RunMode = Literal["incremental", "full"]


@dataclass(frozen=True)
class PipelineRunSummary:
    """Structured summary of a completed or failed PipeCraft ETL execution."""

    run_id: int
    run_code: str
    status: str
    mode: RunMode
    extracted_counts: dict[str, int]
    valid_counts: dict[str, int]
    rejected_counts: dict[str, int]
    staging_counts: dict[str, int]
    warehouse_counts: dict[str, int]
    quarantine_paths: dict[str, Path | None]
    watermarks: dict[str, datetime | None]
    error_message: str | None = None


def run_pipeline(
    mode: RunMode = "incremental",
    use_test_db: bool = False,
    settings: Settings | None = None,
    customers_csv_path: Path | None = None,
    orders_csv_path: Path | None = None,
) -> PipelineRunSummary:
    """Execute the full PipeCraft batch ETL pipeline end-to-end."""
    cfg = settings or get_settings()
    run_code = generate_run_id()
    engine = get_engine(use_test_db=use_test_db, settings=cfg)

    extracted_counts: dict[str, int] = {"products": 0, "customers": 0, "orders": 0}
    valid_counts: dict[str, int] = {"products": 0, "customers": 0, "orders": 0}
    rejected_counts: dict[str, int] = {"products": 0, "customers": 0, "orders": 0}
    staging_counts: dict[str, int] = {"products": 0, "customers": 0, "orders": 0}
    warehouse_counts: dict[str, int] = {"products": 0, "customers": 0, "facts": 0}
    quarantine_paths: dict[str, Path | None] = {"products": None, "customers": None, "orders": None}
    watermarks: dict[str, datetime | None] = {"products": None, "customers": None, "orders": None}

    with engine.begin() as meta_conn:
        db_run_id = start_pipeline_run(
            meta_conn,
            pipeline_name="pipecraft_retail_etl",
            run_mode=mode,
            run_code=run_code,
        )

    try:
        # 1. Extract from API and CSVs (preserving raw snapshots)
        prod_extract = extract_products(settings=cfg)
        cust_extract = extract_customers_csv(source_path=customers_csv_path, settings=cfg)
        ord_extract = extract_orders_csv(source_path=orders_csv_path, settings=cfg)

        extracted_counts = {
            "products": len(prod_extract.records),
            "customers": cust_extract.row_count,
            "orders": ord_extract.row_count,
        }

        # 2. Transform, validate, and quarantine rejected records
        batch = run_transformations(
            raw_products=prod_extract.records,
            raw_customers_df=cust_extract.dataframe,
            raw_orders_df=ord_extract.dataframe,
            run_id=run_code,
            settings=cfg,
        )
        valid_counts = {
            "products": batch.products.valid_count,
            "customers": batch.customers.valid_count,
            "orders": batch.orders.valid_count,
        }
        rejected_counts = {
            "products": batch.products.rejected_count,
            "customers": batch.customers.rejected_count,
            "orders": batch.orders.rejected_count,
        }
        quarantine_paths = batch.quarantine_paths

        # 3. Load staging & warehouse atomically in one transaction
        with engine.begin() as load_conn:
            staging_counts = load_staging_tables(
                load_conn,
                products_df=batch.products.cleaned_df,
                customers_df=batch.customers.cleaned_df,
                orders_df=batch.orders.cleaned_df,
            )

            if mode == "incremental":
                wm_products = get_watermark(load_conn, "products")
                wm_customers = get_watermark(load_conn, "customers")
                wm_orders = get_watermark(load_conn, "orders")
            else:
                wm_products = None
                wm_customers = None
                wm_orders = None

            inc_products = filter_incremental_records(
                batch.products.cleaned_df, "source_updated_at", wm_products
            )
            inc_customers = filter_incremental_records(
                batch.customers.cleaned_df, "source_updated_at", wm_customers
            )
            inc_orders = filter_incremental_records(
                batch.orders.cleaned_df, "updated_at", wm_orders
            )

            wh_res = load_warehouse(
                load_conn,
                products_df=inc_products,
                customers_df=inc_customers,
                orders_df=inc_orders,
            )
            warehouse_counts = {
                "products": wh_res.products_upserted,
                "customers": wh_res.customers_upserted,
                "facts": wh_res.facts_upserted,
            }

            # Advance watermarks only after warehouse upserts succeed
            for source_name, df, ts_col, prev_wm in (
                ("products", inc_products, "source_updated_at", wm_products),
                ("customers", inc_customers, "source_updated_at", wm_customers),
                ("orders", inc_orders, "updated_at", wm_orders),
            ):
                new_wm = max_source_timestamp(df, ts_col)
                if new_wm is not None:
                    upsert_watermark(load_conn, source_name, new_wm)
                    watermarks[source_name] = new_wm
                else:
                    watermarks[source_name] = prev_wm

        total_extracted = sum(extracted_counts.values())
        total_loaded = sum(warehouse_counts.values())
        total_rejected = sum(rejected_counts.values())

        with engine.begin() as meta_conn:
            complete_pipeline_run(
                meta_conn,
                run_id=db_run_id,
                status="success",
                records_extracted=total_extracted,
                records_loaded=total_loaded,
                records_rejected=total_rejected,
            )

        return PipelineRunSummary(
            run_id=db_run_id,
            run_code=run_code,
            status="success",
            mode=mode,
            extracted_counts=extracted_counts,
            valid_counts=valid_counts,
            rejected_counts=rejected_counts,
            staging_counts=staging_counts,
            warehouse_counts=warehouse_counts,
            quarantine_paths=quarantine_paths,
            watermarks=watermarks,
        )
    except Exception as exc:
        log_exception(logger, f"Pipeline run '{run_code}' failed", exc)
        with engine.begin() as meta_conn:
            complete_pipeline_run(
                meta_conn,
                run_id=db_run_id,
                status="failed",
                records_extracted=sum(extracted_counts.values()),
                records_loaded=0,
                records_rejected=sum(rejected_counts.values()),
                error_message=str(exc),
            )
        raise
    finally:
        engine.dispose()
