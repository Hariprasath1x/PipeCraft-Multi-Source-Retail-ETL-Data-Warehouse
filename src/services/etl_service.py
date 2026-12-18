"""Reusable, framework-agnostic ETL service boundary for CLI and background worker."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Connection

from config.settings import Settings, get_settings
from src.db.connection import get_engine
from src.extract.api_extractor import extract_products
from src.extract.csv_extractor import (
    REQUIRED_CUSTOMER_COLUMNS,
    REQUIRED_ORDER_COLUMNS,
    extract_csv,
    extract_customers_csv,
    extract_orders_csv,
)
from src.load.lease_manager import (
    OwnerType,
    ProjectLease,
    acquire_project_lease,
    assert_lease_held_in_tx,
    release_project_lease,
    renew_project_lease,
)
from src.load.metadata_loader import (
    complete_job_in_tx,
    complete_pipeline_run,
    get_run_status,
    get_watermark,
    link_job_to_run,
    start_pipeline_run,
    update_job_stage,
    upsert_watermark,
)
from src.load.quality_loader import persist_run_quality, upload_quarantine_artifacts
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


class UncertainCommitError(RuntimeError):
    """Raised when TX 2 commit outcome cannot be verified against PostgreSQL.

    Callers and recovery processes must NOT mark the run failed or blindly rerun
    the batch; instead, query `metadata.etl_pipeline_runs` by `run_id` once DB
    connectivity is restored to reconcile whether TX 2 committed (`'success'`) or
    rolled back (`'running'`).
    """

    def __init__(
        self,
        run_id: int,
        workspace_id: int,
        project_id: int,
        cause: BaseException,
    ) -> None:
        self.run_id = run_id
        self.workspace_id = workspace_id
        self.project_id = project_id
        self.cause = cause
        super().__init__(
            f"Uncertain commit outcome for run_id={run_id} (ws={workspace_id}, proj={project_id}): {cause}"
        )


class HeartbeatShutdownError(RuntimeError):
    """Raised when the lease heartbeat thread fails to terminate within its bounded timeout."""


class _LeaseHeartbeatThread:
    """Dedicated background thread renewing a project lease using its own DB connections."""

    def __init__(
        self,
        engine,
        lease: ProjectLease,
        ttl_seconds: int,
        interval_seconds: float,
        join_timeout_seconds: float = 5.0,
    ) -> None:
        self._engine = engine
        self._lease = lease
        self._ttl_seconds = ttl_seconds
        self._interval_seconds = interval_seconds
        self._join_timeout_seconds = join_timeout_seconds
        self._stop_event = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run,
            name=f"lease-hb-proj-{lease.project_id}",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.wait(timeout=self._interval_seconds):
            try:
                # Dedicated short-lived connection per heartbeat; never shared across threads
                with self._engine.begin() as hb_conn:
                    if isinstance(hb_conn, Connection):
                        hb_conn.execute(text("SET LOCAL lock_timeout = '3000'"))
                        hb_conn.execute(text("SET LOCAL statement_timeout = '4000'"))
                    renew_project_lease(
                        hb_conn, self._lease, ttl_seconds=self._ttl_seconds
                    )
            except BaseException as exc:
                self._error = exc
                self._stop_event.set()
                break

    def raise_if_failed(self) -> None:
        if self._error is not None:
            raise self._error

    def stop(self) -> None:
        """Signal the heartbeat thread to stop and verify bounded termination."""
        self._stop_event.set()
        if self._thread.ident is None:
            return
        if self._thread.is_alive():
            self._thread.join(timeout=self._join_timeout_seconds)
        if self._thread.is_alive():
            raise HeartbeatShutdownError(
                f"Lease heartbeat thread '{self._thread.name}' did not terminate within "
                f"{self._join_timeout_seconds}s; aborting to prevent concurrent lease activity."
            )


DatasetScope = Literal["all", "products", "customers", "orders"]
VALID_DATASET_SCOPES = frozenset({"all", "products", "customers", "orders"})


@dataclass(frozen=True)
class ETLExecutionRequest:
    """Input contract for executing a workspace/project-scoped ETL batch."""

    workspace_id: int = 1
    project_id: int = 1
    mode: RunMode = "incremental"
    dataset_scope: DatasetScope = "all"
    owner_type: OwnerType = "cli"
    job_id: int | None = None
    use_test_db: bool = False
    settings: Settings | None = None
    products_csv_path: Path | None = None
    customers_csv_path: Path | None = None
    orders_csv_path: Path | None = None
    product_column_mapping: dict[str, str] | None = None
    customer_column_mapping: dict[str, str] | None = None
    order_column_mapping: dict[str, str] | None = None
    lease_ttl_seconds: int = 300
    heartbeat_interval_seconds: float | None = None
    stage_callback: Callable[[str], None] | None = None
    claim_token: str | None = None
    claim_generation: int | None = None
    persist_quality_details: bool = False
    quarantine_storage: Any | None = None


@dataclass(frozen=True)
class ETLRunSummary:
    """Structured summary of a completed or failed PipeCraft ETL execution.

    `workspace_id` and `project_id` default to `(1, 1)` to preserve backward
    compatibility with existing CLI callers and test fixtures.
    """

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
    workspace_id: int = 1
    project_id: int = 1
    fencing_token: int | None = None
    error_message: str | None = None


def _apply_column_mapping(
    df: pd.DataFrame,
    mapping: dict[str, str] | None,
) -> pd.DataFrame:
    """Rename uploaded CSV columns to canonical names using `{canonical: uploaded}`."""
    if not mapping:
        return df
    rename_map = {uploaded: canonical for canonical, uploaded in mapping.items() if uploaded in df.columns}
    return df.rename(columns=rename_map)


def _prepare_product_input(
    products_csv_path: Path | None,
    mapping: dict[str, str] | None,
    settings: Settings,
) -> tuple[list[dict] | pd.DataFrame, int]:
    """Extract products from CSV (when provided) or DummyJSON API (CLI default)."""
    if products_csv_path is not None:
        df = pd.read_csv(products_csv_path)
        df = _apply_column_mapping(df, mapping)
        csv_to_api_aliases = {
            "product_id": "id",
            "unit_price": "price",
            "discount_percentage": "discountPercentage",
            "availability_status": "availabilityStatus",
        }
        rename_aliases = {
            src: dst
            for src, dst in csv_to_api_aliases.items()
            if src in df.columns and dst not in df.columns
        }
        if rename_aliases:
            df = df.rename(columns=rename_aliases)
        return df, len(df)

    api_res = extract_products(settings=settings)
    return api_res.records, len(api_res.records)


def _extract_and_map_csv(
    source_path: Path | None,
    mapping: dict[str, str] | None,
    dataset_name: str,
    required_columns: tuple[str, ...],
    default_extractor,
    settings: Settings,
) -> tuple[pd.DataFrame, int]:
    """Extract CSV (preserving raw snapshot) and apply column mapping when provided."""
    if not mapping:
        res = default_extractor(source_path=source_path, settings=settings)
        return res.dataframe, res.row_count

    assert source_path is not None
    res = extract_csv(
        source_path=source_path,
        required_columns=(),
        dataset_name=dataset_name,
        settings=settings,
    )
    mapped = _apply_column_mapping(res.dataframe, mapping)
    for col in required_columns:
        if col not in mapped.columns:
            mapped[col] = None
    return mapped, res.row_count


def resolve_lease_timing(
    lease_ttl_seconds: int,
    heartbeat_interval_seconds: float | None,
) -> float:
    """Validate lease TTL and heartbeat interval; return effective interval in seconds."""
    if lease_ttl_seconds <= 0:
        raise ValueError("lease_ttl_seconds must be positive.")

    if heartbeat_interval_seconds is not None:
        if heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds must be positive.")
        if heartbeat_interval_seconds >= lease_ttl_seconds:
            raise ValueError(
                "heartbeat_interval_seconds must be strictly less than lease_ttl_seconds."
            )
        return float(heartbeat_interval_seconds)

    return lease_ttl_seconds / 3.0


def execute_etl_batch(request: ETLExecutionRequest) -> ETLRunSummary:
    """Execute a workspace/project-scoped ETL batch with fenced lease & atomic completion."""
    if request.dataset_scope not in VALID_DATASET_SCOPES:
        raise ValueError(f"Unsupported dataset_scope: {request.dataset_scope!r}")

    selected_sources: tuple[str, ...] = (
        ("products", "customers", "orders")
        if request.dataset_scope == "all"
        else (request.dataset_scope,)
    )
    run_products = "products" in selected_sources
    run_customers = "customers" in selected_sources
    run_orders = "orders" in selected_sources

    hb_interval = resolve_lease_timing(
        request.lease_ttl_seconds,
        request.heartbeat_interval_seconds,
    )
    cfg = request.settings or get_settings()
    run_code = generate_run_id()
    engine = get_engine(use_test_db=request.use_test_db, settings=cfg)

    extracted_counts: dict[str, int] = {"products": 0, "customers": 0, "orders": 0}
    valid_counts: dict[str, int] = {"products": 0, "customers": 0, "orders": 0}
    rejected_counts: dict[str, int] = {"products": 0, "customers": 0, "orders": 0}
    staging_counts: dict[str, int] = {"products": 0, "customers": 0, "orders": 0}
    warehouse_counts: dict[str, int] = {"products": 0, "customers": 0, "facts": 0}
    quarantine_paths: dict[str, Path | None] = {"products": None, "customers": None, "orders": None}
    watermarks: dict[str, datetime | None] = {"products": None, "customers": None, "orders": None}

    lease: ProjectLease | None = None
    db_run_id: int | None = None
    heartbeat: _LeaseHeartbeatThread | None = None
    tx1_committed = False
    tx2_attempted = False
    batch = None
    quarantine_keys: dict[str, str | None] = {}

    def _notify_stage(stage: str) -> None:
        if request.stage_callback:
            request.stage_callback(stage)

    try:
        # TX 1: Acquire fenced lease + register running metadata & link job atomically
        with engine.begin() as tx1_conn:
            lease = acquire_project_lease(
                tx1_conn,
                workspace_id=request.workspace_id,
                project_id=request.project_id,
                owner_type=request.owner_type,
                ttl_seconds=request.lease_ttl_seconds,
            )
            db_run_id = start_pipeline_run(
                tx1_conn,
                pipeline_name="pipecraft_retail_etl",
                run_mode=request.mode,
                run_code=run_code,
                workspace_id=request.workspace_id,
                project_id=request.project_id,
            )
            if request.job_id is not None:
                link_job_to_run(
                    tx1_conn,
                    job_id=request.job_id,
                    workspace_id=request.workspace_id,
                    project_id=request.project_id,
                    run_id=db_run_id,
                    stage="extracting",
                    claim_token=request.claim_token,
                    claim_generation=request.claim_generation,
                    increment_attempt=request.claim_token is not None,
                )
        tx1_committed = True

        heartbeat = _LeaseHeartbeatThread(
            engine=engine,
            lease=lease,
            ttl_seconds=request.lease_ttl_seconds,
            interval_seconds=hb_interval,
        )
        heartbeat.start()
        _notify_stage("extracting")

        # Read watermarks (read-only) before extraction/filtering
        wm_products = None
        wm_customers = None
        wm_orders = None
        existing_customer_ids: set[Any] | None = None
        existing_product_ids: set[Any] | None = None
        with engine.begin() as wm_conn:
            if request.mode == "incremental":
                if run_products:
                    wm_products = get_watermark(
                        wm_conn, "products", request.workspace_id, request.project_id
                    )
                if run_customers:
                    wm_customers = get_watermark(
                        wm_conn, "customers", request.workspace_id, request.project_id
                    )
                if run_orders:
                    wm_orders = get_watermark(
                        wm_conn, "orders", request.workspace_id, request.project_id
                    )
            if request.dataset_scope == "orders":
                existing_customer_ids = {
                    r[0]
                    for r in wm_conn.execute(
                        text(
                            "SELECT customer_id FROM warehouse.dim_customers "
                            "WHERE workspace_id = :ws AND project_id = :proj"
                        ),
                        {"ws": request.workspace_id, "proj": request.project_id},
                    ).fetchall()
                }
                existing_product_ids = {
                    r[0]
                    for r in wm_conn.execute(
                        text(
                            "SELECT product_id FROM warehouse.dim_products "
                            "WHERE workspace_id = :ws AND project_id = :proj"
                        ),
                        {"ws": request.workspace_id, "proj": request.project_id},
                    ).fetchall()
                }

        # Extract inputs
        if run_products:
            raw_products, prod_count = _prepare_product_input(
                request.products_csv_path, request.product_column_mapping, cfg
            )
        else:
            raw_products, prod_count = [], 0

        if run_customers:
            cust_df, cust_count = _extract_and_map_csv(
                request.customers_csv_path,
                request.customer_column_mapping,
                "customers",
                REQUIRED_CUSTOMER_COLUMNS,
                extract_customers_csv,
                cfg,
            )
        else:
            cust_df, cust_count = pd.DataFrame(), 0

        if run_orders:
            ord_df, ord_count = _extract_and_map_csv(
                request.orders_csv_path,
                request.order_column_mapping,
                "orders",
                REQUIRED_ORDER_COLUMNS,
                extract_orders_csv,
                cfg,
            )
        else:
            ord_df, ord_count = pd.DataFrame(), 0
        extracted_counts = {
            "products": prod_count,
            "customers": cust_count,
            "orders": ord_count,
        }
        heartbeat.raise_if_failed()

        # Renew lease & advance stage -> transforming
        with engine.begin() as hb_conn:
            renew_project_lease(hb_conn, lease, ttl_seconds=request.lease_ttl_seconds)
            if request.job_id is not None:
                update_job_stage(
                    hb_conn,
                    request.job_id,
                    request.workspace_id,
                    request.project_id,
                    "transforming",
                    claim_token=request.claim_token,
                    claim_generation=request.claim_generation,
                )
        _notify_stage("transforming")

        batch = run_transformations(
            raw_products=raw_products,
            raw_customers_df=cust_df,
            raw_orders_df=ord_df,
            run_id=run_code,
            settings=cfg,
            selected_sources=selected_sources,
            valid_customer_ids=existing_customer_ids,
            valid_product_ids=existing_product_ids,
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
        if request.persist_quality_details and request.quarantine_storage is not None:
            quarantine_keys = upload_quarantine_artifacts(
                batch,
                workspace_id=request.workspace_id,
                project_id=request.project_id,
                run_code=run_code,
                storage=request.quarantine_storage,
            )
        heartbeat.raise_if_failed()

        # Stop periodic heartbeat cleanly before entering TX 2 (which locks lease FOR SHARE)
        heartbeat.stop()
        heartbeat.raise_if_failed()

        # Advance stage -> loading
        with engine.begin() as hb_conn:
            renew_project_lease(hb_conn, lease, ttl_seconds=request.lease_ttl_seconds)
            if request.job_id is not None:
                update_job_stage(
                    hb_conn,
                    request.job_id,
                    request.workspace_id,
                    request.project_id,
                    "loading",
                    claim_token=request.claim_token,
                    claim_generation=request.claim_generation,
                )
        _notify_stage("loading")

        total_extracted = sum(extracted_counts.values())
        total_rejected = sum(rejected_counts.values())

        # TX 2: Atomic Load + Watermark + Run Success + Job Completion + Lease Release
        tx2_attempted = True
        with engine.begin() as load_conn:
            assert_lease_held_in_tx(load_conn, lease)

            staging_counts = load_staging_tables(
                load_conn,
                products_df=batch.products.cleaned_df,
                customers_df=batch.customers.cleaned_df,
                orders_df=batch.orders.cleaned_df,
                workspace_id=request.workspace_id,
                project_id=request.project_id,
                selected_sources=selected_sources,
            )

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
                workspace_id=request.workspace_id,
                project_id=request.project_id,
            )
            warehouse_counts = {
                "products": wh_res.products_upserted,
                "customers": wh_res.customers_upserted,
                "facts": wh_res.facts_upserted,
            }

            for source_name, df, ts_col, prev_wm in (
                ("products", inc_products, "source_updated_at", wm_products),
                ("customers", inc_customers, "source_updated_at", wm_customers),
                ("orders", inc_orders, "updated_at", wm_orders),
            ):
                if source_name not in selected_sources:
                    continue
                new_wm = max_source_timestamp(df, ts_col)
                if new_wm is not None:
                    upsert_watermark(
                        load_conn,
                        source_name,
                        new_wm,
                        workspace_id=request.workspace_id,
                        project_id=request.project_id,
                    )
                    watermarks[source_name] = new_wm
                else:
                    watermarks[source_name] = prev_wm

            total_loaded = sum(warehouse_counts.values())
            complete_pipeline_run(
                load_conn,
                run_id=db_run_id,
                status="success",
                records_extracted=total_extracted,
                records_loaded=total_loaded,
                records_rejected=total_rejected,
                workspace_id=request.workspace_id,
                project_id=request.project_id,
            )
            if request.job_id is not None:
                complete_job_in_tx(
                    load_conn,
                    job_id=request.job_id,
                    workspace_id=request.workspace_id,
                    project_id=request.project_id,
                    status="completed",
                    records_processed=total_extracted,
                    records_accepted=sum(valid_counts.values()),
                    records_rejected=total_rejected,
                    claim_token=request.claim_token,
                    claim_generation=request.claim_generation,
                )
            if request.persist_quality_details and batch is not None:
                persist_run_quality(
                    load_conn,
                    workspace_id=request.workspace_id,
                    project_id=request.project_id,
                    run_id=db_run_id,
                    job_id=request.job_id,
                    batch=batch,
                    quarantine_keys=quarantine_keys,
                    selected_sources=selected_sources,
                )
            release_project_lease(load_conn, lease)

        _notify_stage("completed")
        return ETLRunSummary(
            run_id=db_run_id,
            run_code=run_code,
            workspace_id=request.workspace_id,
            project_id=request.project_id,
            status="success",
            mode=request.mode,
            extracted_counts=extracted_counts,
            valid_counts=valid_counts,
            rejected_counts=rejected_counts,
            staging_counts=staging_counts,
            warehouse_counts=warehouse_counts,
            quarantine_paths=quarantine_paths,
            watermarks=watermarks,
            fencing_token=lease.fencing_token,
        )
    except Exception as exc:
        if heartbeat is not None:
            heartbeat.stop()

        # Reconcile uncertain commit outcomes before deciding whether to mark failed
        if tx2_attempted and db_run_id is not None:
            try:
                with engine.begin() as check_conn:
                    observed_status = get_run_status(
                        check_conn, db_run_id, request.workspace_id, request.project_id
                    )
            except Exception as reconcile_exc:
                log_exception(
                    logger,
                    f"Cannot verify TX2 commit outcome for run_id={db_run_id}",
                    reconcile_exc,
                )
                raise UncertainCommitError(
                    run_id=db_run_id,
                    workspace_id=request.workspace_id,
                    project_id=request.project_id,
                    cause=reconcile_exc,
                ) from exc

            if observed_status == "success":
                logger.warning(
                    "Uncertain commit resolved as COMMITTED for run_id=%d; returning success.",
                    db_run_id,
                )
                return ETLRunSummary(
                    run_id=db_run_id,
                    run_code=run_code,
                    workspace_id=request.workspace_id,
                    project_id=request.project_id,
                    status="success",
                    mode=request.mode,
                    extracted_counts=extracted_counts,
                    valid_counts=valid_counts,
                    rejected_counts=rejected_counts,
                    staging_counts=staging_counts,
                    warehouse_counts=warehouse_counts,
                    quarantine_paths=quarantine_paths,
                    watermarks=watermarks,
                    fencing_token=lease.fencing_token if lease else None,
                )
            if observed_status is None:
                raise UncertainCommitError(
                    run_id=db_run_id,
                    workspace_id=request.workspace_id,
                    project_id=request.project_id,
                    cause=exc,
                ) from exc

        log_exception(logger, f"Pipeline run '{run_code}' failed", exc)
        if tx1_committed and db_run_id is not None:
            with engine.begin() as fail_conn:
                complete_pipeline_run(
                    fail_conn,
                    run_id=db_run_id,
                    status="failed",
                    records_extracted=sum(extracted_counts.values()),
                    records_loaded=0,
                    records_rejected=sum(rejected_counts.values()),
                    error_message=str(exc),
                    workspace_id=request.workspace_id,
                    project_id=request.project_id,
                )
                if request.job_id is not None:
                    complete_job_in_tx(
                        fail_conn,
                        job_id=request.job_id,
                        workspace_id=request.workspace_id,
                        project_id=request.project_id,
                        status="failed",
                        records_processed=sum(extracted_counts.values()),
                        records_accepted=0,
                        records_rejected=sum(rejected_counts.values()),
                        error_message=str(exc),
                        claim_token=request.claim_token,
                        claim_generation=request.claim_generation,
                    )
                if request.persist_quality_details and batch is not None:
                    persist_run_quality(
                        fail_conn,
                        workspace_id=request.workspace_id,
                        project_id=request.project_id,
                        run_id=db_run_id,
                        job_id=request.job_id,
                        batch=batch,
                        quarantine_keys=quarantine_keys,
                        selected_sources=selected_sources,
                    )
                if lease is not None:
                    release_project_lease(fail_conn, lease)
        raise
    finally:
        if heartbeat is not None:
            heartbeat.stop()
        engine.dispose()
