"""REL-02 end-to-end failure recovery, fencing, concurrency, and rollback tests on pipecraft_test."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading
import uuid

import pandas as pd
import pytest
from sqlalchemy import text

from backend.app.repositories.platform_repo import DatasetRecord  # noqa: F401
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository
from backend.app.services.auth_service import hash_password
from backend.worker.runner import (
    _requeue_job,
    claim_next_job,
    recover_stale_jobs,
)
from src.db.connection import get_engine
from src.load.metadata_loader import JobOwnershipError, complete_job_in_tx, link_job_to_run, start_pipeline_run
from src.load.warehouse_loader import upsert_dim_customers, upsert_dim_products, upsert_fact_sales


@pytest.fixture()
def rel02_env():
    """Create an isolated workspace and project on pipecraft_test and clean up afterward."""
    engine = get_engine(use_test_db=True)
    assert engine.url.database == "pipecraft_test"
    repo = SqlAlchemyPlatformRepository(engine=engine)
    suffix = uuid.uuid4().hex[:8]
    user = repo.create_user_and_workspace(
        email=f"rel02-{suffix}@example.com",
        password_hash=hash_password("Rel02StrongPass123!"),
        full_name="REL02 Tester",
        workspace_name=f"REL02 Workspace {suffix}",
    )
    project = repo.create_project(user.workspace_id, f"rel02-proj-{suffix}", "REL-02 test project")
    yield engine, repo, user.workspace_id, project.project_id
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM warehouse.fact_sales WHERE workspace_id = :ws"), {"ws": user.workspace_id})
        conn.execute(text("DELETE FROM warehouse.dim_customers WHERE workspace_id = :ws"), {"ws": user.workspace_id})
        conn.execute(text("DELETE FROM warehouse.dim_products WHERE workspace_id = :ws"), {"ws": user.workspace_id})
        conn.execute(text("DELETE FROM platform.project_execution_locks WHERE workspace_id = :ws"), {"ws": user.workspace_id})
        conn.execute(text("DELETE FROM platform.etl_jobs WHERE workspace_id = :ws"), {"ws": user.workspace_id})
        conn.execute(text("DELETE FROM metadata.etl_pipeline_runs WHERE workspace_id = :ws"), {"ws": user.workspace_id})
        conn.execute(text("DELETE FROM platform.projects WHERE workspace_id = :ws"), {"ws": user.workspace_id})
        conn.execute(text("DELETE FROM platform.workspaces WHERE workspace_id = :ws"), {"ws": user.workspace_id})
        conn.execute(text("DELETE FROM platform.users WHERE user_id = :uid"), {"uid": user.user_id})


def test_scenario_a_and_b_interruption_recovery_and_stale_fencing(rel02_env) -> None:
    """Worker A is interrupted, stale recovery requeues, Worker B claims, and Worker A is fenced."""
    engine, repo, ws_id, proj_id = rel02_env
    job = repo.create_job(ws_id, proj_id, "full")

    # Worker A claims job (generation=1)
    claim_a = claim_next_job(engine)
    assert claim_a is not None
    assert claim_a.job_id == job.job_id
    assert claim_a.claim_generation == 1

    # Simulate Worker A heartbeat going stale
    stale_time = datetime.now(timezone.utc) - timedelta(minutes=30)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE platform.etl_jobs SET worker_heartbeat_at = :ts, started_at = :ts WHERE job_id = :jid"),
            {"ts": stale_time, "jid": job.job_id},
        )

    recovered = recover_stale_jobs(engine, stale_job_seconds=60)
    assert recovered == 1

    # Idempotent second recovery call does not re-recover or corrupt
    assert recover_stale_jobs(engine, stale_job_seconds=60) == 0

    # Worker B claims the recovered job (generation=2)
    claim_b = claim_next_job(engine)
    assert claim_b is not None
    assert claim_b.job_id == job.job_id
    assert claim_b.claim_generation > claim_a.claim_generation
    assert claim_b.claim_token != claim_a.claim_token

    # Stale Worker A cannot requeue or complete Worker B's job
    assert _requeue_job(engine, claim_a, "stale") is False
    with engine.begin() as conn:
        with pytest.raises(JobOwnershipError):
            complete_job_in_tx(
                conn,
                job_id=claim_a.job_id,
                workspace_id=ws_id,
                project_id=proj_id,
                status="completed",
                claim_token=claim_a.claim_token,
                claim_generation=claim_a.claim_generation,
                records_processed=0,
                records_accepted=0,
                records_rejected=0,
            )

    # Worker B links a run and completes cleanly
    with engine.begin() as conn:
        run_id = start_pipeline_run(
            conn,
            pipeline_name="pipecraft",
            run_code=f"rel02-{uuid.uuid4().hex[:8]}",
            run_mode="full",
            workspace_id=ws_id,
            project_id=proj_id,
        )
        link_job_to_run(conn, job_id=claim_b.job_id, run_id=run_id, workspace_id=ws_id, project_id=proj_id)
        complete_job_in_tx(
            conn,
            job_id=claim_b.job_id,
            workspace_id=ws_id,
            project_id=proj_id,
            status="completed",
            claim_token=claim_b.claim_token,
            claim_generation=claim_b.claim_generation,
            records_processed=3,
            records_accepted=3,
            records_rejected=0,
        )

    final_job = repo.get_job(ws_id, proj_id, job.job_id)
    assert final_job is not None and final_job.status == "completed"


def test_scenario_c_and_d_warehouse_rollback_and_idempotent_retry(rel02_env) -> None:
    """Failed warehouse transaction rolls back completely; retry upserts without duplicates."""
    engine, _repo, ws_id, proj_id = rel02_env
    cust_df = pd.DataFrame([{
        "customer_id": "C-1", "full_name": "Aarav", "email": "a@example.com",
        "city": "Pune", "country": "India", "segment": "Retail", "signup_date": pd.Timestamp("2024-05-01").date(),
        "source_updated_at": pd.Timestamp("2024-05-01T00:00:00Z"),
    }])
    prod_df = pd.DataFrame([{
        "product_id": 1, "title": "Starter Widget", "category": "General", "brand": "Pipe",
        "unit_price": 10.0, "stock": 10, "sku": "SKU-1", "discount_percentage": 0.0,
        "rating": 5.0, "availability_status": "in_stock",
        "source_created_at": pd.Timestamp("2024-05-01T00:00:00Z"),
        "source_updated_at": pd.Timestamp("2024-05-01T00:00:00Z"),
    }])
    fact_df = pd.DataFrame([{
        "order_id": "ORD-1", "order_item_id": 1, "customer_id": "C-1", "product_id": 1,
        "order_date": pd.Timestamp("2026-01-15").date(), "quantity": 1, "unit_price": 10.0,
        "discount_amount": 0.0, "gross_amount": 10.0, "net_amount": 10.0,
        "order_status": "completed", "updated_at": pd.Timestamp("2026-01-15T10:00:00Z"),
    }])

    # Scenario C: fault after dim_customers inside bounded transaction
    with pytest.raises(RuntimeError, match="injected failure"):
        with engine.begin() as conn:
            upsert_dim_customers(conn, cust_df, workspace_id=ws_id, project_id=proj_id)
            raise RuntimeError("injected failure")

    with engine.begin() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM warehouse.dim_customers WHERE workspace_id = :ws AND project_id = :p"),
            {"ws": ws_id, "p": proj_id},
        ).scalar_one()
        assert cnt == 0

    # Scenario D: retry twice — idempotent upsert produces exactly 1 row each
    for _ in range(2):
        with engine.begin() as conn:
            upsert_dim_customers(conn, cust_df, workspace_id=ws_id, project_id=proj_id)
            upsert_dim_products(conn, prod_df, workspace_id=ws_id, project_id=proj_id)
            upsert_fact_sales(conn, fact_df, workspace_id=ws_id, project_id=proj_id)

    with engine.begin() as conn:
        c_cnt = conn.execute(text("SELECT COUNT(*) FROM warehouse.dim_customers WHERE workspace_id = :ws"), {"ws": ws_id}).scalar_one()
        p_cnt = conn.execute(text("SELECT COUNT(*) FROM warehouse.dim_products WHERE workspace_id = :ws"), {"ws": ws_id}).scalar_one()
        f_cnt = conn.execute(text("SELECT COUNT(*) FROM warehouse.fact_sales WHERE workspace_id = :ws"), {"ws": ws_id}).scalar_one()
        assert (c_cnt, p_cnt, f_cnt) == (1, 1, 1)


def test_scenario_e_concurrent_workers_skip_locked(rel02_env) -> None:
    """Two concurrent workers with a Barrier never claim the same job."""
    engine, repo, ws_id, proj_id = rel02_env
    job = repo.create_job(ws_id, proj_id, "full")
    barrier = threading.Barrier(2)

    def worker_claim():
        barrier.wait(timeout=5)
        return claim_next_job(engine)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker_claim)
        f2 = pool.submit(worker_claim)
        r1, r2 = f1.result(timeout=10), f2.result(timeout=10)

    claimed = [r for r in (r1, r2) if r is not None]
    assert len(claimed) == 1
    assert claimed[0].job_id == job.job_id


def test_scenario_f_active_job_not_recovered(rel02_env) -> None:
    """An active job with a fresh heartbeat is not touched by recover_stale_jobs."""
    engine, repo, ws_id, proj_id = rel02_env
    job = repo.create_job(ws_id, proj_id, "full")
    claim = claim_next_job(engine)
    assert claim is not None and claim.job_id == job.job_id

    recovered = recover_stale_jobs(engine, stale_job_seconds=300)
    assert recovered == 0
