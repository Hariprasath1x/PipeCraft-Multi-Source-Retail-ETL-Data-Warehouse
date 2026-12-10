"""PostgreSQL session advisory lock coordination for storage lifecycle operations."""

from __future__ import annotations

from types import TracebackType

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from src.utils.logger import get_logger

logger = get_logger(__name__)

CLEANUP_ADVISORY_LOCK_NAME = "pipecraft_str02_cleanup"


class CleanupLockError(RuntimeError):
    """Raised when the storage lifecycle advisory lock cannot be acquired."""


class CleanupAdvisoryLock:
    """Context manager acquiring a non-blocking PostgreSQL session advisory lock.

    Uses ``pg_try_advisory_lock(hashtext(:lock_name))`` on a dedicated session
    connection so no table locks or long-lived transactions are held across
    storage I/O. Fails closed whenever the lock is already held or the database
    is unreachable. Cooperative only: does not protect against unrelated
    external S3 writers outside PipeCraft.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        lock_name: str = CLEANUP_ADVISORY_LOCK_NAME,
    ) -> None:
        if not lock_name.strip():
            raise ValueError("lock_name must be non-empty.")
        self._engine = engine
        self._lock_name = lock_name
        self._conn: Connection | None = None
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    def __enter__(self) -> "CleanupAdvisoryLock":
        conn: Connection | None = None
        try:
            conn = self._engine.connect()
            row = conn.execute(
                text("SELECT pg_try_advisory_lock(hashtext(:lock_name))"),
                {"lock_name": self._lock_name},
            ).fetchone()
            acquired = bool(row[0]) if row is not None else False
        except SQLAlchemyError as exc:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            raise CleanupLockError(
                f"Failed to acquire storage cleanup advisory lock '{self._lock_name}': {exc}"
            ) from exc

        if not acquired:
            conn.close()
            raise CleanupLockError(
                f"Storage cleanup advisory lock '{self._lock_name}' is already held by another process."
            )

        self._conn = conn
        self._acquired = True
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        conn = self._conn
        self._conn = None
        was_acquired = self._acquired
        self._acquired = False
        if conn is None:
            return
        try:
            if was_acquired:
                conn.execute(
                    text("SELECT pg_advisory_unlock(hashtext(:lock_name))"),
                    {"lock_name": self._lock_name},
                )
        except Exception as exc:
            logger.warning(
                "Failed to release cleanup advisory lock '%s' cleanly: %s",
                self._lock_name,
                exc,
            )
        finally:
            try:
                conn.close()
            except Exception:
                pass
