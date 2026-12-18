"""PostgreSQL-backed asynchronous ETL worker using FOR UPDATE SKIP LOCKED."""

from __future__ import annotations

import argparse
import random
import signal
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import (
    DataError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    NotSupportedError,
    OperationalError,
    ProgrammingError,
    TimeoutError as SATimeoutError,
)

from backend.app.config import BackendSettings, get_backend_settings
from backend.app.repositories.platform_repo import JobRecord
from backend.app.repositories.sqlalchemy_platform_repo import (
    _row_to_dataset,
    _row_to_job,
    datasets_table,
    etl_jobs_table,
)
from backend.app.storage.base import (
    S3StorageBackend,
    StorageBackend,
    StorageError,
    StorageObjectNotFoundError,
    TransientStorageError,
)
from backend.app.storage.local import LocalStorageBackend
from config.settings import Settings, get_settings
from src.db.connection import get_engine
from src.load.lease_manager import LeaseAcquisitionError, LeaseFencingError
from src.load.metadata_loader import (
    JobOwnershipError,
    complete_pipeline_run,
    start_pipeline_run,
)
from src.services.etl_service import (
    ETLExecutionRequest,
    ETLRunSummary,
    UncertainCommitError,
    execute_etl_batch,
)
from src.transform.coordinator import generate_run_id
from src.utils.logger import get_logger, log_exception

logger = get_logger(__name__)


class JobValidationError(ValueError):
    """Raised when a queued job's datasets or mappings are invalid."""


@dataclass(frozen=True)
class WorkerConfig:
    """Configuration for the PipeCraft PostgreSQL background worker."""

    poll_interval_seconds: float = 2.0
    claim_lease_seconds: int = 30
    stale_job_seconds: int = 360
    lease_ttl_seconds: int = 300
    heartbeat_interval_seconds: float | None = None
    use_test_db: bool = False
    local_storage_dir: Path = Path("data/uploads")
    storage_backend: str = "local"
    s3_bucket_name: str = ""
    s3_region: str = ""
    s3_endpoint_url: str | None = None
    s3_key_prefix: str = ""
    db_retry_initial_seconds: float = 2.0
    db_retry_max_seconds: float = 30.0
    db_retry_max_attempts: int = 10
    db_retry_jitter_ratio: float = 0.2


def is_transient_db_error(exc: BaseException) -> bool:
    """Return True only for transient PostgreSQL connectivity/pool outages.

    Permanent errors (SQL syntax/schema errors, data/integrity violations,
    authentication failures, and application/fencing errors) return False.
    """
    if isinstance(
        exc,
        (ProgrammingError, DataError, IntegrityError, NotSupportedError),
    ):
        return False

    if isinstance(exc, (DisconnectionError, InterfaceError, SATimeoutError)):
        return True

    if isinstance(exc, OperationalError):
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if isinstance(sqlstate, str) and sqlstate.startswith(("28", "42", "22", "23")):
            # 28*: invalid auth, 42*: syntax/missing object, 22*/23*: data/integrity
            return False
        return True

    return False


def compute_backoff_delay(
    attempt: int,
    initial_seconds: float,
    max_seconds: float,
    jitter_ratio: float = 0.2,
) -> float:
    """Compute bounded exponential backoff with positive jitter."""
    exponent = max(0, attempt - 1)
    base = min(max_seconds, initial_seconds * (2**exponent))
    jitter = random.uniform(0.0, base * max(0.0, jitter_ratio))
    return min(max_seconds, max(0.05, base + jitter))


def claim_next_job(
    engine: Engine,
    claim_lease_seconds: int = 30,
) -> JobRecord | None:
    """Atomically claim the oldest queued job whose project has no active lease."""
    claim_token = uuid4().hex
    with engine.begin() as conn:
        row = conn.execute(
            text(
                """
                SELECT j.job_id
                FROM platform.etl_jobs j
                WHERE j.status = 'queued'
                  AND (
                    j.worker_heartbeat_at IS NULL
                    OR j.worker_heartbeat_at < NOW() - make_interval(secs => :claim_lease_seconds)
                  )
                  AND NOT EXISTS (
                    SELECT 1
                    FROM platform.project_execution_locks pel
                    WHERE pel.project_id = j.project_id
                      AND pel.expires_at > NOW()
                  )
                ORDER BY j.created_at ASC, j.job_id ASC
                FOR UPDATE OF j SKIP LOCKED
                LIMIT 1;
                """
            ),
            {"claim_lease_seconds": claim_lease_seconds},
        ).fetchone()
        if row is None:
            return None

        claimed = conn.execute(
            text(
                """
                UPDATE platform.etl_jobs
                SET worker_heartbeat_at = NOW(),
                    claim_token = :claim_token,
                    claim_generation = claim_generation + 1,
                    error_message = NULL
                WHERE job_id = :job_id
                RETURNING *;
                """
            ),
            {"job_id": int(row.job_id), "claim_token": claim_token},
        ).one()
        return _row_to_job(claimed)


def _fail_queued_job_with_run(
    engine: Engine,
    job: JobRecord,
    error_message: str,
) -> bool:
    """Transition a queued job (run_id IS NULL) to failed if claim is still owned."""
    safe_msg = error_message[:1000]
    with engine.begin() as conn:
        owned = conn.execute(
            text(
                """
                SELECT 1
                FROM platform.etl_jobs
                WHERE job_id = :job_id
                  AND workspace_id = :workspace_id
                  AND project_id = :project_id
                  AND status = 'queued'
                  AND claim_token = :claim_token
                  AND claim_generation = :claim_generation
                FOR UPDATE;
                """
            ),
            {
                "job_id": job.job_id,
                "workspace_id": job.workspace_id,
                "project_id": job.project_id,
                "claim_token": job.claim_token,
                "claim_generation": job.claim_generation,
            },
        ).fetchone()
        if owned is None:
            return False

        run_id = start_pipeline_run(
            conn,
            pipeline_name="pipecraft_retail_etl",
            run_mode=job.execution_mode,
            run_code=generate_run_id(),
            workspace_id=job.workspace_id,
            project_id=job.project_id,
        )
        complete_pipeline_run(
            conn,
            run_id=run_id,
            status="failed",
            records_extracted=0,
            records_loaded=0,
            records_rejected=0,
            error_message=safe_msg,
            workspace_id=job.workspace_id,
            project_id=job.project_id,
        )
        res = conn.execute(
            text(
                """
                UPDATE platform.etl_jobs
                SET run_id = :run_id,
                    status = 'failed',
                    current_stage = 'failed',
                    error_message = :error_message,
                    claim_token = NULL,
                    worker_heartbeat_at = NOW(),
                    finished_at = NOW()
                WHERE job_id = :job_id
                  AND workspace_id = :workspace_id
                  AND project_id = :project_id
                  AND claim_token = :claim_token
                  AND claim_generation = :claim_generation;
                """
            ),
            {
                "run_id": run_id,
                "error_message": safe_msg,
                "job_id": job.job_id,
                "workspace_id": job.workspace_id,
                "project_id": job.project_id,
                "claim_token": job.claim_token,
                "claim_generation": job.claim_generation,
            },
        )
        return res.rowcount > 0


def _requeue_job(engine: Engine, job: JobRecord, reason: str) -> bool:
    """Return a job to queued state only if the caller still owns the active claim."""
    with engine.begin() as conn:
        res = conn.execute(
            text(
                """
                UPDATE platform.etl_jobs
                SET status = 'queued',
                    current_stage = 'queued',
                    run_id = NULL,
                    worker_heartbeat_at = NULL,
                    claim_token = NULL,
                    finished_at = NULL,
                    error_message = :reason
                WHERE job_id = :job_id
                  AND workspace_id = :workspace_id
                  AND project_id = :project_id
                  AND claim_token = :claim_token
                  AND claim_generation = :claim_generation;
                """
            ),
            {
                "reason": reason[:1000],
                "job_id": job.job_id,
                "workspace_id": job.workspace_id,
                "project_id": job.project_id,
                "claim_token": job.claim_token,
                "claim_generation": job.claim_generation,
            },
        )
        return res.rowcount > 0


def recover_stale_jobs(
    engine: Engine,
    stale_job_seconds: int = 360,
    claim_lease_seconds: int = 30,
) -> int:
    """Reconcile or recover jobs left behind by crashed workers and invalidate old claims."""
    recovered = 0
    with engine.begin() as conn:
        candidates = conn.execute(
            text(
                """
                SELECT *
                FROM platform.etl_jobs
                WHERE (
                    status IN ('validating', 'extracting', 'transforming', 'loading')
                    AND (
                        worker_heartbeat_at IS NULL
                        OR worker_heartbeat_at < NOW() - make_interval(secs => :stale_seconds)
                    )
                ) OR (
                    status = 'queued'
                    AND worker_heartbeat_at IS NOT NULL
                    AND worker_heartbeat_at < NOW() - make_interval(secs => :claim_lease_seconds)
                )
                ORDER BY job_id ASC
                FOR UPDATE SKIP LOCKED;
                """
            ),
            {
                "stale_seconds": stale_job_seconds,
                "claim_lease_seconds": claim_lease_seconds,
            },
        ).all()

        for row in candidates:
            job = _row_to_job(row)
            active_lock = conn.execute(
                text(
                    """
                    SELECT 1
                    FROM platform.project_execution_locks
                    WHERE project_id = :project_id
                      AND expires_at > NOW();
                    """
                ),
                {"project_id": job.project_id},
            ).fetchone()
            if active_lock is not None:
                continue

            if job.status == "queued":
                conn.execute(
                    text(
                        """
                        UPDATE platform.etl_jobs
                        SET worker_heartbeat_at = NULL,
                            claim_token = NULL,
                            claim_generation = claim_generation + 1,
                            error_message = 'Previous worker claim expired; re-queued.'
                        WHERE job_id = :job_id;
                        """
                    ),
                    {"job_id": job.job_id},
                )
                recovered += 1
                continue

            # Active stage with run_id IS NOT NULL
            run_row = conn.execute(
                text(
                    """
                    SELECT status
                    FROM metadata.etl_pipeline_runs
                    WHERE workspace_id = :workspace_id
                      AND project_id = :project_id
                      AND run_id = :run_id;
                    """
                ),
                {
                    "workspace_id": job.workspace_id,
                    "project_id": job.project_id,
                    "run_id": job.run_id,
                },
            ).fetchone()

            if run_row is not None and run_row.status == "success":
                conn.execute(
                    text(
                        """
                        UPDATE platform.etl_jobs
                        SET status = 'completed',
                            current_stage = 'completed',
                            claim_token = NULL,
                            claim_generation = claim_generation + 1,
                            finished_at = COALESCE(finished_at, NOW()),
                            error_message = NULL
                        WHERE job_id = :job_id;
                        """
                    ),
                    {"job_id": job.job_id},
                )
                recovered += 1
                continue

            if run_row is not None and run_row.status == "running":
                complete_pipeline_run(
                    conn,
                    run_id=job.run_id,  # type: ignore[arg-type]
                    status="failed",
                    records_extracted=0,
                    records_loaded=0,
                    records_rejected=0,
                    error_message="Worker heartbeat expired before transaction commit.",
                    workspace_id=job.workspace_id,
                    project_id=job.project_id,
                )

            if job.attempt_count < job.max_attempts:
                conn.execute(
                    text(
                        """
                        UPDATE platform.etl_jobs
                        SET status = 'queued',
                            current_stage = 'queued',
                            run_id = NULL,
                            worker_heartbeat_at = NULL,
                            claim_token = NULL,
                            claim_generation = claim_generation + 1,
                            finished_at = NULL,
                            error_message = 'Recovered stale worker job; re-queued for retry.'
                        WHERE job_id = :job_id;
                        """
                    ),
                    {"job_id": job.job_id},
                )
            else:
                conn.execute(
                    text(
                        """
                        UPDATE platform.etl_jobs
                        SET status = 'failed',
                            current_stage = 'failed',
                            claim_token = NULL,
                            claim_generation = claim_generation + 1,
                            finished_at = COALESCE(finished_at, NOW()),
                            error_message = 'Max retry attempts exceeded after worker crash.'
                        WHERE job_id = :job_id;
                        """
                    ),
                    {"job_id": job.job_id},
                )
            recovered += 1

    return recovered


def build_worker_storage(config: WorkerConfig) -> StorageBackend:
    """Instantiate the configured StorageBackend for the worker process."""
    if config.storage_backend == "local":
        return LocalStorageBackend(config.local_storage_dir)
    if config.storage_backend == "s3":
        return S3StorageBackend(
            bucket_name=config.s3_bucket_name,
            region=config.s3_region,
            endpoint_url=config.s3_endpoint_url,
            prefix=config.s3_key_prefix,
        )
    raise ValueError(f"Unsupported storage backend: {config.storage_backend}")


def _resolve_job_inputs(
    engine: Engine,
    job: JobRecord,
    storage: StorageBackend,
    work_dir: Path,
) -> tuple[
    Path | None,
    dict[str, str] | None,
    Path | None,
    dict[str, str] | None,
    Path | None,
    dict[str, str] | None,
]:
    """Resolve mapped dataset CSVs into an isolated temporary directory via StorageBackend."""
    scope = job.dataset_scope
    if scope not in {"all", "products", "customers", "orders"}:
        raise JobValidationError(
            f"Unsupported dataset_scope '{scope}' for project {job.project_id}."
        )

    stmt = (
        select(datasets_table)
        .where(
            datasets_table.c.workspace_id == job.workspace_id,
            datasets_table.c.project_id == job.project_id,
        )
        .order_by(datasets_table.c.created_at.desc(), datasets_table.c.dataset_id.desc())
    )
    with engine.connect() as conn:
        rows = conn.execute(stmt).all()

    latest: dict[str, object] = {}
    for r in rows:
        ds = _row_to_dataset(r)
        if ds.dataset_type not in latest:
            latest[ds.dataset_type] = ds

    required_types = ("customers", "orders") if scope == "all" else (scope,)
    for required_type in required_types:
        if required_type not in latest:
            raise JobValidationError(
                f"Missing required '{required_type}' dataset for project {job.project_id}."
            )
        ds = latest[required_type]
        if ds.status != "mapped":  # type: ignore[attr-defined]
            raise JobValidationError(
                f"Dataset '{required_type}' is not mapped (status={ds.status})."  # type: ignore[attr-defined]
            )

    if scope == "all":
        products_ds = latest.get("products")
        if products_ds is not None and products_ds.status != "mapped":  # type: ignore[attr-defined]
            raise JobValidationError(
                f"Uploaded 'products' dataset is not mapped (status={products_ds.status})."  # type: ignore[attr-defined]
            )

    def _stage_csv(dataset_type: str, storage_key: str, label: str) -> Path:
        target = work_dir / f"{dataset_type}.csv"
        try:
            return storage.download_to_path(storage_key, target)
        except (StorageObjectNotFoundError, FileNotFoundError) as exc:
            raise JobValidationError(f"{label} CSV file is missing from storage.") from exc

    products_path: Path | None = None
    products_mapping: dict[str, str] | None = None
    customers_path: Path | None = None
    customers_mapping: dict[str, str] | None = None
    orders_path: Path | None = None
    orders_mapping: dict[str, str] | None = None

    if scope in {"all", "products"}:
        products_ds = latest.get("products")
        if products_ds is not None:
            products_path = _stage_csv("products", products_ds.storage_key, "Products")  # type: ignore[attr-defined]
            products_mapping = dict(products_ds.column_mapping)  # type: ignore[attr-defined]

    if scope in {"all", "customers"}:
        customers_ds = latest["customers"]
        customers_path = _stage_csv("customers", customers_ds.storage_key, "Customers")  # type: ignore[attr-defined]
        customers_mapping = dict(customers_ds.column_mapping)  # type: ignore[attr-defined]

    if scope in {"all", "orders"}:
        orders_ds = latest["orders"]
        orders_path = _stage_csv("orders", orders_ds.storage_key, "Orders")  # type: ignore[attr-defined]
        orders_mapping = dict(orders_ds.column_mapping)  # type: ignore[attr-defined]

    return (
        products_path,
        products_mapping,
        customers_path,
        customers_mapping,
        orders_path,
        orders_mapping,
    )


def _read_owned_attempts(engine: Engine, job: JobRecord) -> tuple[int, int] | None:
    """Return (attempt_count, max_attempts) only if job is still owned by this claim."""
    with engine.connect() as conn:
        row = conn.execute(
            select(etl_jobs_table.c.attempt_count, etl_jobs_table.c.max_attempts).where(
                etl_jobs_table.c.job_id == job.job_id,
                etl_jobs_table.c.workspace_id == job.workspace_id,
                etl_jobs_table.c.project_id == job.project_id,
                etl_jobs_table.c.claim_token == job.claim_token,
                etl_jobs_table.c.claim_generation == job.claim_generation,
            )
        ).fetchone()
    if row is None:
        return None
    return int(row.attempt_count), int(row.max_attempts)


def process_job(
    engine: Engine,
    job: JobRecord,
    config: WorkerConfig,
    etl_settings: Settings | None = None,
    storage: StorageBackend | None = None,
) -> ETLRunSummary | None:
    """Execute a claimed ETL job using execute_etl_batch() with claim ownership & retry safety."""
    active_storage = storage or build_worker_storage(config)
    with tempfile.TemporaryDirectory(prefix=f"pipecraft_job_{job.job_id}_") as tmp_dir:
        work_dir = Path(tmp_dir)
        try:
            (
                products_path,
                products_mapping,
                customers_path,
                customers_mapping,
                orders_path,
                orders_mapping,
            ) = _resolve_job_inputs(engine, job, active_storage, work_dir)
        except JobValidationError as exc:
            logger.warning(
                "Validation failed for job_id=%d (ws=%d, proj=%d): %s",
                job.job_id,
                job.workspace_id,
                job.project_id,
                exc,
            )
            _fail_queued_job_with_run(engine, job, str(exc))
            return None
        except TransientStorageError as exc:
            logger.warning(
                "Transient storage outage staging job_id=%d (ws=%d, proj=%d); re-queueing: %s",
                job.job_id,
                job.workspace_id,
                job.project_id,
                exc,
            )
            _requeue_job(engine, job, f"Transient storage error: {exc}")
            return None
        except StorageError as exc:
            log_exception(
                logger,
                f"Permanent storage error staging job_id={job.job_id} (ws={job.workspace_id}, proj={job.project_id})",
                exc,
            )
            _fail_queued_job_with_run(engine, job, f"Storage access failed: {exc}")
            return None

        mode = "full" if job.execution_mode == "full" else "incremental"
        request = ETLExecutionRequest(
            workspace_id=job.workspace_id,
            project_id=job.project_id,
            mode=mode,
            dataset_scope=job.dataset_scope,
            owner_type="worker",
            job_id=job.job_id,
            use_test_db=config.use_test_db,
            settings=etl_settings,
            products_csv_path=products_path,
            customers_csv_path=customers_path,
            orders_csv_path=orders_path,
            product_column_mapping=products_mapping,
            customer_column_mapping=customers_mapping,
            order_column_mapping=orders_mapping,
            lease_ttl_seconds=config.lease_ttl_seconds,
            heartbeat_interval_seconds=config.heartbeat_interval_seconds,
            claim_token=job.claim_token,
            claim_generation=job.claim_generation,
            persist_quality_details=True,
            quarantine_storage=active_storage,
        )

        try:
            summary = execute_etl_batch(request)
            logger.info(
                "Completed job_id=%d (ws=%d, proj=%d, run_id=%d, status=%s)",
                job.job_id,
                job.workspace_id,
                job.project_id,
                summary.run_id,
                summary.status,
            )
            return summary
        except UncertainCommitError as exc:
            # Never blindly retry or mark failed when TX 2 commit outcome is uncertain.
            log_exception(
                logger,
                f"Uncertain commit for job_id={job.job_id} run_id={exc.run_id}; manual/recovery reconciliation required",
                exc,
            )
            return None
        except JobOwnershipError as exc:
            logger.warning(
                "Stale claim aborted for job_id=%d (gen=%d): %s",
                job.job_id,
                job.claim_generation,
                exc,
            )
            return None
        except LeaseAcquisitionError as exc:
            # Project is temporarily locked by another active runner (CLI or worker).
            # Re-queue without consuming an ETL retry attempt.
            logger.info(
                "Project %d locked during job_id=%d start; re-queueing without consuming ETL attempt: %s",
                job.project_id,
                job.job_id,
                exc,
            )
            _requeue_job(engine, job, f"Waiting for active project lease: {exc}")
            return None
        except (LeaseFencingError, Exception) as exc:
            counts = _read_owned_attempts(engine, job)
            if counts is None:
                logger.warning(
                    "Job %d ownership lost before error handling; leaving newer claim untouched.",
                    job.job_id,
                )
                return None
            attempts, max_attempts = counts
            log_exception(
                logger,
                f"ETL execution failed for job_id={job.job_id} attempt={attempts}/{max_attempts}",
                exc,
            )
            if attempts < max_attempts:
                _requeue_job(engine, job, f"Attempt {attempts} failed: {exc}")
            else:
                with engine.begin() as conn:
                    conn.execute(
                        text(
                            """
                            UPDATE platform.etl_jobs
                            SET claim_token = NULL
                            WHERE job_id = :job_id
                              AND workspace_id = :workspace_id
                              AND project_id = :project_id
                              AND claim_token = :claim_token
                              AND claim_generation = :claim_generation;
                            """
                        ),
                        {
                            "job_id": job.job_id,
                            "workspace_id": job.workspace_id,
                            "project_id": job.project_id,
                            "claim_token": job.claim_token,
                            "claim_generation": job.claim_generation,
                        },
                    )
            return None


class ETLWorker:
    """Bounded-polling worker loop with graceful shutdown."""

    def __init__(
        self,
        engine: Engine,
        config: WorkerConfig,
        etl_settings: Settings | None = None,
    ) -> None:
        self._engine = engine
        self._config = config
        self._etl_settings = etl_settings
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run_once(self) -> bool:
        """Recover stale jobs, claim at most one queued job, and process it."""
        recover_stale_jobs(
            self._engine,
            stale_job_seconds=self._config.stale_job_seconds,
            claim_lease_seconds=self._config.claim_lease_seconds,
        )
        job = claim_next_job(
            self._engine,
            claim_lease_seconds=self._config.claim_lease_seconds,
        )
        if job is None:
            return False
        process_job(
            self._engine,
            job,
            self._config,
            etl_settings=self._etl_settings,
        )
        return True

    def run_forever(self, max_iterations: int | None = None) -> None:
        iterations = 0
        consecutive_db_failures = 0
        while not self._stop_event.is_set():
            try:
                processed = self.run_once()
            except Exception as exc:
                if not is_transient_db_error(exc):
                    log_exception(
                        logger,
                        "Permanent worker error encountered; stopping without retry",
                        exc,
                    )
                    raise

                consecutive_db_failures += 1
                if consecutive_db_failures >= self._config.db_retry_max_attempts:
                    log_exception(
                        logger,
                        f"Transient PostgreSQL outage persisted for {consecutive_db_failures} "
                        "consecutive attempts; exiting for supervisor restart",
                        exc,
                    )
                    raise

                delay = compute_backoff_delay(
                    consecutive_db_failures,
                    self._config.db_retry_initial_seconds,
                    self._config.db_retry_max_seconds,
                    self._config.db_retry_jitter_ratio,
                )
                logger.warning(
                    "Transient PostgreSQL outage (attempt %d/%d); backing off %.2fs: %s",
                    consecutive_db_failures,
                    self._config.db_retry_max_attempts,
                    delay,
                    type(exc).__name__,
                )
                self._engine.dispose()
                if self._stop_event.wait(timeout=delay):
                    logger.info(
                        "Shutdown requested during PostgreSQL outage backoff; exiting cleanly."
                    )
                    break
                continue

            if consecutive_db_failures > 0:
                logger.info(
                    "Worker recovered from transient PostgreSQL outage after %d failed attempt(s).",
                    consecutive_db_failures,
                )
                consecutive_db_failures = 0

            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if not processed:
                self._stop_event.wait(timeout=self._config.poll_interval_seconds)


def build_worker_config(
    backend_settings: BackendSettings | None = None,
    use_test_db: bool = False,
    poll_interval_seconds: float = 2.0,
) -> WorkerConfig:
    bs = backend_settings or get_backend_settings()
    return WorkerConfig(
        poll_interval_seconds=poll_interval_seconds,
        use_test_db=use_test_db,
        local_storage_dir=bs.local_storage_dir,
        storage_backend=bs.storage_backend,
        s3_bucket_name=bs.s3_bucket_name,
        s3_region=bs.s3_region,
        s3_endpoint_url=bs.s3_endpoint_url,
        s3_key_prefix=bs.s3_key_prefix,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PipeCraft 2.0 PostgreSQL ETL Worker")
    parser.add_argument("--once", action="store_true", help="Process at most one job and exit")
    parser.add_argument("--test-db", action="store_true", help="Target pipecraft_test database")
    parser.add_argument("--poll-interval", type=float, default=2.0, help="Poll interval in seconds")
    args = parser.parse_args(argv)

    etl_settings = get_settings()
    engine = get_engine(use_test_db=args.test_db, settings=etl_settings)
    config = build_worker_config(
        use_test_db=args.test_db,
        poll_interval_seconds=args.poll_interval,
    )
    worker = ETLWorker(engine=engine, config=config, etl_settings=etl_settings)

    def _handle_signal(_signum: int, _frame: object) -> None:
        logger.info("Shutdown signal received; stopping ETL worker after current step.")
        worker.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        if args.once:
            worker.run_once()
        else:
            worker.run_forever()
    except Exception as exc:
        log_exception(logger, "ETL worker terminated with error", exc)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
