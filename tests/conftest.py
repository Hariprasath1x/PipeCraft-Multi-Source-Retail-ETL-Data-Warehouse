"""Shared Pytest fixtures and mandatory test-database safety guards."""

from __future__ import annotations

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


def is_platform_migrated(conn: Connection) -> bool:
    """Return True if 03_platform_and_workspace_isolation.sql has been applied."""
    return (
        conn.execute(text("SELECT to_regclass('platform.projects') IS NOT NULL;")).scalar_one()
        is True
    )


def reset_test_database(conn: Connection) -> None:
    """Truncate test tables in pipecraft_test and re-seed CLI default (1, 1) if migrated."""
    assert_safe_test_database(conn)
    migrated = is_platform_migrated(conn)

    if migrated:
        conn.execute(
            text(
                """
                TRUNCATE TABLE
                    platform.project_execution_locks,
                    platform.etl_jobs,
                    platform.audit_logs,
                    platform.datasets,
                    platform.pending_uploads,
                    warehouse.fact_sales,
                    warehouse.dim_customers,
                    warehouse.dim_products,
                    staging.stg_orders,
                    staging.stg_customers,
                    staging.stg_products,
                    metadata.etl_pipeline_runs,
                    metadata.etl_watermarks,
                    platform.projects,
                    platform.workspaces,
                    platform.users
                RESTART IDENTITY CASCADE;
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO platform.workspaces (workspace_id, name, owner_user_id, is_cli_default)
                VALUES (1, 'Local CLI Default Workspace', NULL, TRUE);

                INSERT INTO platform.projects (project_id, workspace_id, name, description)
                VALUES (1, 1, 'Local CLI Default Project', 'Default project for PipeCraft CLI executions');

                SELECT setval(
                    pg_get_serial_sequence('platform.workspaces', 'workspace_id'),
                    COALESCE((SELECT MAX(workspace_id) FROM platform.workspaces), 1)
                );
                SELECT setval(
                    pg_get_serial_sequence('platform.projects', 'project_id'),
                    COALESCE((SELECT MAX(project_id) FROM platform.projects), 1)
                );
                """
            )
        )
    else:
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
