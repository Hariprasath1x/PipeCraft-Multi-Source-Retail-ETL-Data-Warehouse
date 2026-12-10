"""Liveness and persistence-aware readiness endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse

from backend.app.config import BackendSettings
from backend.app.dependencies import get_platform_repo, get_settings_dep
from backend.app.repositories.platform_repo import PlatformRepository

router = APIRouter(tags=["health"])


@router.get("/health")
def healthcheck() -> dict[str, str]:
    """Backward-compatible liveness endpoint (zero external dependencies)."""
    return {"status": "ok", "service": "pipecraft-api"}


@router.get("/health/live")
def liveness_check() -> dict[str, str]:
    """Process liveness probe; never touches PostgreSQL or worker state."""
    return {"status": "alive", "service": "pipecraft-api"}


@router.get("/health/ready")
def readiness_check(
    settings: BackendSettings = Depends(get_settings_dep),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> JSONResponse:
    """Persistence-aware, read-only readiness probe."""
    if settings.platform_persistence == "memory":
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "ready",
                "persistence": "memory",
                "service": "pipecraft-api",
            },
        )

    try:
        repo.verify_schema_ready()
    except Exception:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "not_ready",
                "persistence": "postgres",
                "service": "pipecraft-api",
            },
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "status": "ready",
            "persistence": "postgres",
            "service": "pipecraft-api",
        },
    )
