"""Workspace/project-scoped Retail Analytics endpoints."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status

from backend.app.dependencies import get_platform_repo, require_project_access
from backend.app.repositories.platform_repo import (
    AnalyticsUnavailableError,
    PlatformRepository,
    ProjectRecord,
)
from backend.app.schemas.analytics import AnalyticsOverviewResponse

router = APIRouter(tags=["analytics"])


@router.get(
    "/projects/{project_id}/analytics/overview",
    response_model=AnalyticsOverviewResponse,
)
def get_analytics_overview(
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    order_status: str | None = Query(default=None, max_length=32),
    top_limit: int = Query(default=10, ge=1, le=25),
) -> AnalyticsOverviewResponse:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="date_from must be on or before date_to.",
        )
    try:
        return repo.get_project_analytics(
            project.workspace_id,
            project.project_id,
            date_from=date_from,
            date_to=date_to,
            order_status=order_status,
            top_limit=top_limit,
        )
    except AnalyticsUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "ANALYTICS_UNAVAILABLE",
                "message": str(exc),
            },
        ) from exc
