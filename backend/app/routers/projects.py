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
)
from backend.app.schemas.projects import (
    CreateProjectRequest,
    DashboardSummaryResponse,
    PipelineRunSummaryResponse,
    ProjectResponse,
)

router = APIRouter(tags=["projects"])


def _to_project_response(
    project: ProjectRecord,
    repo: PlatformRepository,
) -> ProjectResponse:
    last_job = repo.get_project_last_job(project.workspace_id, project.project_id)
    last_status = last_job.status if last_job is not None else None
    last_run_at = (
        (last_job.finished_at or last_job.started_at or last_job.created_at)
        if last_job is not None
        else None
    )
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
    summary = repo.get_dashboard_summary(current_user.workspace_id, limit_runs=10)
    return DashboardSummaryResponse(
        total_runs=summary.total_runs,
        successful_runs=summary.successful_runs,
        failed_runs=summary.failed_runs,
        total_records_processed=summary.total_records_processed,
        total_records_rejected=summary.total_records_rejected,
        latest_status=summary.latest_status,
        recent_runs=[
            PipelineRunSummaryResponse(
                run_id=item.run_id,
                run_code=item.run_code,
                project_id=item.project_id,
                project_name=item.project_name,
                execution_mode="full" if item.execution_mode == "full" else "incremental",
                status=item.status,
                current_stage=item.current_stage,
                records_processed=item.records_processed,
                records_accepted=item.records_accepted,
                records_rejected=item.records_rejected,
                started_at=item.started_at,
                finished_at=item.finished_at,
                error_message=item.error_message,
            )
            for item in summary.recent_runs
        ],
        recent_projects=[_to_project_response(p, repo) for p in projects],
    )
