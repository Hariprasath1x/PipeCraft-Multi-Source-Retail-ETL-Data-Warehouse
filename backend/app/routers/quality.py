"""Workspace/project-scoped Data Quality and quarantine artifact endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from backend.app.dependencies import (
    get_platform_repo,
    get_storage_backend,
    require_project_access,
)
from backend.app.repositories.platform_repo import (
    PlatformRepository,
    ProjectRecord,
    QualityUnavailableError,
)
from backend.app.schemas.quality import (
    PaginatedRejectedRecords,
    QualityRunOverview,
    SourceName,
)
from backend.app.storage.base import StorageBackend

router = APIRouter(tags=["quality"])


def _raise_unavailable(exc: QualityUnavailableError) -> None:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "code": "QUALITY_UNAVAILABLE",
            "message": str(exc),
        },
    ) from exc


@router.get(
    "/projects/{project_id}/quality/runs",
    response_model=list[QualityRunOverview],
)
def list_quality_runs(
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
    limit: int = Query(default=20, ge=1, le=50),
) -> list[QualityRunOverview]:
    try:
        return repo.list_quality_runs(project.workspace_id, project.project_id, limit=limit)
    except QualityUnavailableError as exc:
        _raise_unavailable(exc)


@router.get(
    "/projects/{project_id}/quality/runs/{run_id}",
    response_model=QualityRunOverview,
)
def get_quality_run(
    run_id: int,
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> QualityRunOverview:
    try:
        run_info = repo.get_quality_run(project.workspace_id, project.project_id, run_id)
    except QualityUnavailableError as exc:
        _raise_unavailable(exc)
    if run_info is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="ETL run not found.",
        )
    return run_info


@router.get(
    "/projects/{project_id}/quality/runs/{run_id}/rejected",
    response_model=PaginatedRejectedRecords,
)
def list_rejected_records(
    run_id: int,
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
    source_name: SourceName | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> PaginatedRejectedRecords:
    try:
        run_info = repo.get_quality_run(project.workspace_id, project.project_id, run_id)
        if run_info is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="ETL run not found.",
            )
        page_data = repo.list_rejected_records(
            project.workspace_id,
            project.project_id,
            run_id,
            source_name=source_name,
            page=page,
            page_size=page_size,
        )
    except QualityUnavailableError as exc:
        _raise_unavailable(exc)
    return PaginatedRejectedRecords(
        items=page_data.items,
        total=page_data.total,
        page=page_data.page,
        page_size=page_data.page_size,
        total_pages=page_data.total_pages,
    )


@router.get("/projects/{project_id}/quality/runs/{run_id}/download")
def download_quarantine_artifact(
    run_id: int,
    source_name: SourceName = Query(...),
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
    storage: StorageBackend = Depends(get_storage_backend),
) -> Response:
    try:
        storage_key = repo.get_quarantine_artifact_key(
            project.workspace_id, project.project_id, run_id, source_name
        )
    except QualityUnavailableError as exc:
        _raise_unavailable(exc)

    if not storage_key or not storage.exists(storage_key):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Quarantine artifact not found for this run and source.",
        )

    csv_bytes = storage.get_bytes(storage_key)
    filename = f"run_{run_id}_{source_name}_rejected.csv"
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
