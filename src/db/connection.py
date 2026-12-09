"""PostgreSQL database engine and connection helpers using SQLAlchemy + psycopg v3."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from config.settings import Settings, get_settings


def get_engine(
    use_test_db: bool = False,
    settings: Settings | None = None,
    echo: bool = False,
) -> Engine:
    """Create a SQLAlchemy Engine configured for the dev or test PostgreSQL database."""
    cfg = settings or get_settings()
    db_url = cfg.build_database_url(use_test_db=use_test_db)
    return create_engine(db_url, echo=echo, pool_pre_ping=True)


@contextmanager
def get_connection(
    use_test_db: bool = False,
    settings: Settings | None = None,
) -> Iterator[Connection]:
    """Yield a transactional SQLAlchemy connection that commits or rolls back cleanly."""
    engine = get_engine(use_test_db=use_test_db, settings=settings)
    try:
        with engine.begin() as conn:
            yield conn
    finally:
        engine.dispose()


def verify_connection(
    use_test_db: bool = False,
    settings: Settings | None = None,
) -> dict[str, str]:
    """Verify PostgreSQL connectivity and return database, user, and server version."""
    with get_connection(use_test_db=use_test_db, settings=settings) as conn:
        row = conn.execute(
            text("SELECT current_database(), current_user, version();")
        ).one()
    return {
        "database": str(row[0]),
        "user": str(row[1]),
        "version": str(row[2]),
    }
