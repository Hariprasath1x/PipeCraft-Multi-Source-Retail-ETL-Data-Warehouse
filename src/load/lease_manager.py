"""Fenced project-level execution lease manager for CLI and web worker parity."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection

from src.utils.logger import get_logger

logger = get_logger(__name__)

OwnerType = Literal["cli", "worker"]


class LeaseAcquisitionError(RuntimeError):
    """Raised when another active runner holds an unexpired lease for the project."""


class LeaseFencingError(RuntimeError):
    """Raised when a runner's lease expired or was reassigned to a newer fencing token."""


@dataclass(frozen=True)
class ProjectLease:
    """Represents an acquired, fenced execution lease for a single project."""

    workspace_id: int
    project_id: int
    owner_type: OwnerType
    owner_token: str
    fencing_token: int


def acquire_project_lease(
    conn: Connection,
    workspace_id: int,
    project_id: int,
    owner_type: OwnerType,
    owner_token: str | None = None,
    ttl_seconds: int = 300,
) -> ProjectLease:
    """Acquire or take over an expired execution lease with monotonic fencing."""
    token = owner_token or uuid4().hex
    row = conn.execute(
        text(
            """
            INSERT INTO platform.project_execution_locks (
                project_id, workspace_id, owner_type, owner_token,
                fencing_token, acquired_at, heartbeat_at, expires_at
            )
            VALUES (
                :project_id, :workspace_id, :owner_type, :owner_token,
                1, NOW(), NOW(), NOW() + make_interval(secs => :ttl_seconds)
            )
            ON CONFLICT (project_id) DO UPDATE
            SET owner_type    = EXCLUDED.owner_type,
                owner_token   = EXCLUDED.owner_token,
                fencing_token = platform.project_execution_locks.fencing_token + 1,
                acquired_at   = NOW(),
                heartbeat_at  = NOW(),
                expires_at    = NOW() + make_interval(secs => :ttl_seconds)
            WHERE platform.project_execution_locks.expires_at < NOW()
            RETURNING fencing_token;
            """
        ),
        {
            "project_id": project_id,
            "workspace_id": workspace_id,
            "owner_type": owner_type,
            "owner_token": token,
            "ttl_seconds": ttl_seconds,
        },
    ).fetchone()

    if row is None:
        raise LeaseAcquisitionError(
            f"Project {project_id} is currently locked by another active execution."
        )

    fencing_token = int(row[0])
    logger.info(
        "Acquired project lease: project_id=%d, owner_type=%s, fencing_token=%d",
        project_id,
        owner_type,
        fencing_token,
    )
    return ProjectLease(
        workspace_id=workspace_id,
        project_id=project_id,
        owner_type=owner_type,
        owner_token=token,
        fencing_token=fencing_token,
    )


def renew_project_lease(
    conn: Connection,
    lease: ProjectLease,
    ttl_seconds: int = 300,
) -> None:
    """Extend lease expiry and heartbeat; abort if fencing token or owner changed."""
    row = conn.execute(
        text(
            """
            UPDATE platform.project_execution_locks
            SET heartbeat_at = NOW(),
                expires_at   = NOW() + make_interval(secs => :ttl_seconds)
            WHERE project_id    = :project_id
              AND owner_token   = :owner_token
              AND fencing_token = :fencing_token
              AND expires_at    > NOW()
            RETURNING fencing_token;
            """
        ),
        {
            "project_id": lease.project_id,
            "owner_token": lease.owner_token,
            "fencing_token": lease.fencing_token,
            "ttl_seconds": ttl_seconds,
        },
    ).fetchone()

    if row is None:
        raise LeaseFencingError(
            f"Lease lost during renewal for project_id={lease.project_id} "
            f"(fencing_token={lease.fencing_token})."
        )


def assert_lease_held_in_tx(conn: Connection, lease: ProjectLease) -> None:
    """Verify and lock (FOR SHARE) the lease row inside the load transaction."""
    row = conn.execute(
        text(
            """
            SELECT 1
            FROM platform.project_execution_locks
            WHERE project_id    = :project_id
              AND owner_token   = :owner_token
              AND fencing_token = :fencing_token
              AND expires_at    > NOW()
            FOR SHARE;
            """
        ),
        {
            "project_id": lease.project_id,
            "owner_token": lease.owner_token,
            "fencing_token": lease.fencing_token,
        },
    ).fetchone()

    if row is None:
        raise LeaseFencingError(
            f"Stale execution aborted: lease no longer held for project_id={lease.project_id} "
            f"(fencing_token={lease.fencing_token})."
        )


def release_project_lease(conn: Connection, lease: ProjectLease) -> None:
    """Release the execution lease only if still owned by (owner_token, fencing_token)."""
    conn.execute(
        text(
            """
            DELETE FROM platform.project_execution_locks
            WHERE project_id    = :project_id
              AND owner_token   = :owner_token
              AND fencing_token = :fencing_token;
            """
        ),
        {
            "project_id": lease.project_id,
            "owner_token": lease.owner_token,
            "fencing_token": lease.fencing_token,
        },
    )
    logger.info(
        "Released project lease: project_id=%d, fencing_token=%d",
        lease.project_id,
        lease.fencing_token,
    )
