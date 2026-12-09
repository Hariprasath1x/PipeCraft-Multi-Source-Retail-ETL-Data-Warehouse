"""Workspace-scoped project CRUD and dashboard summary endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status

from backend.app.dependencies import (
    get_current_user,
    get_platform_repo,
    require_project_access,
)
from backend.app.repositories.platform_repo import (
    PlatformRepository,
    ProjectRecord,
    UserRecord,
    empty_project_last_run,
)
from backend.app.schemas.projects import (
    CreateProjectRequest,
    DashboardSummaryResponse,
    ProjectResponse,
)

router = APIRouter(tags=["projects"])


def _to_project_response(
    project: ProjectRecord,
    repo: PlatformRepository,
) -> ProjectResponse:
    last_status, last_run_at = empty_project_last_run()
    return ProjectResponse(
        project_id=project.project_id,
        workspace_id=project.workspace_id,
        name=project.name,
        description=project.description,
        dataset_count=repo.count_datasets(project.workspace_id, project.project_id),
        last_run_status=last_status,
        last_run_at=last_run_at,
        created_at=project.created_at,
    )


@router.get("/projects", response_model=list[ProjectResponse])
def list_projects(
    current_user: UserRecord = Depends(get_current_user),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> list[ProjectResponse]:
    projects = repo.list_projects(current_user.workspace_id)
    return [_to_project_response(p, repo) for p in projects]


@router.post("/projects", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: CreateProjectRequest,
    current_user: UserRecord = Depends(get_current_user),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> ProjectResponse:
    project = repo.create_project(
        workspace_id=current_user.workspace_id,
        name=payload.name,
        description=payload.description,
    )
    repo.record_audit_log(
        current_user.workspace_id,
        current_user.user_id,
        "project.created",
        "project",
        str(project.project_id),
    )
    return _to_project_response(project, repo)


@router.get("/projects/{project_id}", response_model=ProjectResponse)
def get_project(
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> ProjectResponse:
    return _to_project_response(project, repo)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(
    project: ProjectRecord = Depends(require_project_access),
    current_user: UserRecord = Depends(get_current_user),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> None:
    repo.soft_delete_project(project.workspace_id, project.project_id)
    repo.record_audit_log(
        current_user.workspace_id,
        current_user.user_id,
        "project.deleted",
        "project",
        str(project.project_id),
    )
    return None


@router.get("/dashboard/summary", response_model=DashboardSummaryResponse)
def get_dashboard_summary(
    current_user: UserRecord = Depends(get_current_user),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> DashboardSummaryResponse:
    projects = repo.list_projects(current_user.workspace_id)[:5]
    return DashboardSummaryResponse(
        total_runs=0,
        successful_runs=0,
        failed_runs=0,
        total_records_processed=0,
        total_records_rejected=0,
        latest_status=None,
        recent_runs=[],
        recent_projects=[_to_project_response(p, repo) for p in projects],
    )
