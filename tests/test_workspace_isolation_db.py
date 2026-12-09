"""Live PostgreSQL integration tests for multi-project isolation & lease fencing.

These tests require 03_platform_and_workspace_isolation.sql to be applied to
pipecraft_test and will automatically skip until Phase 2B-3 executes the migration.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import text

from config.settings import get_settings
from src.db.connection import get_engine
from src.load.lease_manager import (
    LeaseAcquisitionError,
    LeaseFencingError,
    acquire_project_lease,
    assert_lease_held_in_tx,
    release_project_lease,
    renew_project_lease,
)
from src.load.metadata_loader import get_watermark, upsert_watermark
from src.load.staging_loader import load_staging_tables
from src.load.warehouse_loader import load_warehouse
from tests.conftest import is_platform_migrated


def _test_db_is_migrated() -> bool:
    engine = get_engine(use_test_db=True)
    try:
        with engine.begin() as conn:
            return is_platform_migrated(conn)
    except Exception:
        return False
    finally:
        engine.dispose()


pytestmark = pytest.mark.skipif(
    not _test_db_is_migrated(),
    reason="Pending Phase 2B-3: pipecraft_test has not yet been migrated with 03_platform_and_workspace_isolation.sql",
)


def _seed_workspace_and_project(conn, workspace_id: int, project_id: int, name: str) -> None:
    conn.execute(
        text(
            """
            INSERT INTO platform.workspaces (workspace_id, name, is_cli_default)
            VALUES (:ws, :wname, FALSE)
            ON CONFLICT (workspace_id) DO NOTHING;
            """
        ),
        {"ws": workspace_id, "wname": f"WS {workspace_id}"},
    )
    conn.execute(
        text(
            """
            INSERT INTO platform.projects (project_id, workspace_id, name)
            VALUES (:proj, :ws, :pname)
            ON CONFLICT (project_id) DO NOTHING;
            """
        ),
        {"proj": project_id, "ws": workspace_id, "pname": name},
    )


def test_two_projects_with_overlapping_ids_stay_isolated(test_db_engine) -> None:
    with test_db_engine.begin() as conn:
        _seed_workspace_and_project(conn, 2, 10, "Project A")
        _seed_workspace_and_project(conn, 3, 20, "Project B")

        prods_a = pd.DataFrame(
            [
                {
                    "product_id": 1,
                    "title": "Project A Product",
                    "category": "a",
                    "brand": "A",
                    "sku": "A-1",
                    "unit_price": 10.0,
                    "discount_percentage": 0.0,
                    "rating": 4.0,
                    "stock": 5,
                    "availability_status": "In Stock",
                    "source_created_at": None,
                    "source_updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
                }
            ]
        )
        prods_b = prods_a.copy()
        prods_b.loc[0, "title"] = "Project B Product"
        prods_b.loc[0, "unit_price"] = 99.0

        custs = pd.DataFrame(
            [
                {
                    "customer_id": "CUST-1",
                    "full_name": "Shared ID Customer",
                    "email": "c@example.com",
                    "city": "Pune",
                    "country": "India",
                    "segment": "Retail",
                    "signup_date": date(2024, 1, 1),
                    "source_updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
                }
            ]
        )
        ords = pd.DataFrame(
            [
                {
                    "order_id": "ORD-1",
                    "order_item_id": 1,
                    "customer_id": "CUST-1",
                    "product_id": 1,
                    "order_date": date(2026, 1, 10),
                    "quantity": 1,
                    "unit_price": 10.0,
                    "discount_amount": 0.0,
                    "net_amount": 10.0,
                    "order_status": "completed",
                    "updated_at": datetime(2026, 1, 10, tzinfo=timezone.utc),
                }
            ]
        )

        load_staging_tables(conn, prods_a, custs, ords, workspace_id=2, project_id=10)
        load_staging_tables(conn, prods_b, custs, ords, workspace_id=3, project_id=20)
        load_warehouse(conn, prods_a, custs, ords, workspace_id=2, project_id=10)
        load_warehouse(conn, prods_b, custs, ords, workspace_id=3, project_id=20)

        upsert_watermark(conn, "orders", datetime(2026, 1, 10, tzinfo=timezone.utc), 2, 10)
        assert get_watermark(conn, "orders", 3, 20) is None

        titles = conn.execute(
            text("SELECT project_id, title FROM warehouse.dim_products ORDER BY project_id;")
        ).all()
        assert titles == [(10, "Project A Product"), (20, "Project B Product")]


def test_lease_conflict_expiry_fencing_and_independent_projects(test_db_engine) -> None:
    with test_db_engine.begin() as conn:
        _seed_workspace_and_project(conn, 2, 10, "Project A")
        _seed_workspace_and_project(conn, 2, 11, "Project B")

        lease_a = acquire_project_lease(conn, 2, 10, "worker", ttl_seconds=60)
        # Active lease renewal succeeds
        renew_project_lease(conn, lease_a, ttl_seconds=60)

        # Different project succeeds independently
        lease_b = acquire_project_lease(conn, 2, 11, "worker", ttl_seconds=60)
        assert lease_a.fencing_token == 1 and lease_b.fencing_token == 1

        # Same project fails while unexpired
        with pytest.raises(LeaseAcquisitionError):
            acquire_project_lease(conn, 2, 10, "cli", ttl_seconds=60)

        # Simulate expiry -> expired lease renewal must fail
        conn.execute(
            text("UPDATE platform.project_execution_locks SET expires_at = NOW() - INTERVAL '1 minute' WHERE project_id = 10;")
        )
        with pytest.raises(LeaseFencingError):
            renew_project_lease(conn, lease_a, ttl_seconds=60)

        # New runner takes over with incremented fencing_token
        lease_a2 = acquire_project_lease(conn, 2, 10, "cli", ttl_seconds=60)
        assert lease_a2.fencing_token == 2

        # Old stale lease_a fails renewal and FOR SHARE fencing check
        with pytest.raises(LeaseFencingError):
            renew_project_lease(conn, lease_a, ttl_seconds=60)
        with pytest.raises(LeaseFencingError):
            assert_lease_held_in_tx(conn, lease_a)

        release_project_lease(conn, lease_a2)
        release_project_lease(conn, lease_b)
