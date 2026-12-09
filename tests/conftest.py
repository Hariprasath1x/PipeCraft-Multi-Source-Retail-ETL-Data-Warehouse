"""Shared Pytest fixtures and mandatory test-database safety guards."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

from config.settings import get_settings
from src.db.connection import get_engine

REQUIRED_TEST_DB_NAME = "pipecraft_test"


def assert_safe_test_database(conn: Connection) -> None:
    """Refuse destructive test operations if connected to anything other than pipecraft_test."""
    current_db = str(conn.execute(text("SELECT current_database();")).scalar_one())
    if current_db != REQUIRED_TEST_DB_NAME:
        raise RuntimeError(
            f"SAFETY ABORT: Refusing destructive test operation on database "
            f"'{current_db}'. Expected '{REQUIRED_TEST_DB_NAME}'."
        )


def reset_test_database(conn: Connection) -> None:
    """Truncate all staging, warehouse, and metadata tables in pipecraft_test."""
    assert_safe_test_database(conn)
    conn.execute(
        text(
            """
            TRUNCATE TABLE
                warehouse.fact_sales,
                warehouse.dim_customers,
                warehouse.dim_products,
                staging.stg_orders,
                staging.stg_customers,
                staging.stg_products,
                metadata.etl_pipeline_runs,
                metadata.etl_watermarks
            RESTART IDENTITY CASCADE;
            """
        )
    )


@pytest.fixture()
def test_db_engine():
    """Provide a SQLAlchemy Engine bound strictly to pipecraft_test."""
    cfg = get_settings()
    if cfg.test_db_name != REQUIRED_TEST_DB_NAME:
        raise RuntimeError(
            f"TEST_DB_NAME must be '{REQUIRED_TEST_DB_NAME}', got '{cfg.test_db_name}'."
        )
    engine = get_engine(use_test_db=True, settings=cfg)
    with engine.begin() as conn:
        reset_test_database(conn)
    try:
        yield engine
    finally:
        with engine.begin() as conn:
            reset_test_database(conn)
        engine.dispose()
