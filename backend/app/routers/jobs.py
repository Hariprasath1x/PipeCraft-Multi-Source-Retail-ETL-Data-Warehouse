"""Workspace/project-scoped asynchronous ETL job submission and monitoring endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from backend.app.dependencies import (
    get_current_user,
    get_platform_repo,
    require_project_access,
)
from backend.app.repositories.platform_repo import (
    ActiveJobExistsError,
    DatasetRecord,
    JobRecord,
    PlatformRepository,
    ProjectRecord,
    UserRecord,
)
from backend.app.schemas.jobs import CreateJobRequest, DatasetScope, ExecutionMode, JobResponse

router = APIRouter(tags=["jobs"])


def _to_job_response(job: JobRecord) -> JobResponse:
    mode: ExecutionMode = "full" if job.execution_mode == "full" else "incremental"
    scope: DatasetScope = (
        job.dataset_scope
        if job.dataset_scope in ("all", "products", "customers", "orders")
        else "all"
    )
    return JobResponse(
        job_id=job.job_id,
        workspace_id=job.workspace_id,
        project_id=job.project_id,
        run_id=job.run_id,
        execution_mode=mode,
        dataset_scope=scope,
        status=job.status,
        current_stage=job.current_stage,
        records_processed=job.records_processed,
        records_accepted=job.records_accepted,
        records_rejected=job.records_rejected,
        error_message=job.error_message,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        worker_heartbeat_at=job.worker_heartbeat_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        created_at=job.created_at,
    )


def _validate_project_datasets_ready(
    datasets: list[DatasetRecord],
    dataset_scope: DatasetScope = "all",
) -> None:
    """Verify required datasets exist and are mapped before enqueueing an ETL job."""
    latest_by_type: dict[str, DatasetRecord] = {}
    for ds in datasets:
        if ds.dataset_type not in latest_by_type:
            latest_by_type[ds.dataset_type] = ds

    if dataset_scope == "all":
        required_types: tuple[str, ...] = ("customers", "orders")
    else:
        required_types = (dataset_scope,)

    for required_type in required_types:
        ds = latest_by_type.get(required_type)
        if ds is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Upload and map a '{required_type}' dataset before running the pipeline.",
            )
        if ds.status != "mapped":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dataset '{required_type}' must be mapped before running the pipeline.",
            )

    if dataset_scope == "all":
        products_ds = latest_by_type.get("products")
        if products_ds is not None and products_ds.status != "mapped":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded 'products' dataset must be mapped before running the pipeline.",
            )


@router.post(
    "/projects/{project_id}/jobs",
    response_model=JobResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_etl_job(
    payload: CreateJobRequest,
    project: ProjectRecord = Depends(require_project_access),
    current_user: UserRecord = Depends(get_current_user),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> JobResponse:
    datasets = repo.list_datasets(project.workspace_id, project.project_id)
    _validate_project_datasets_ready(datasets, payload.dataset_scope)

    try:
        job = repo.create_job(
            workspace_id=project.workspace_id,
            project_id=project.project_id,
            execution_mode=payload.execution_mode,
            dataset_scope=payload.dataset_scope,
        )
    except ActiveJobExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    repo.record_audit_log(
        current_user.workspace_id,
        current_user.user_id,
        "job.submitted",
        "etl_job",
        str(job.job_id),
    )
    return _to_job_response(job)


@router.get("/projects/{project_id}/jobs", response_model=list[JobResponse])
def list_project_jobs(
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> list[JobResponse]:
    jobs = repo.list_jobs(project.workspace_id, project.project_id)
    return [_to_job_response(j) for j in jobs]


@router.get("/projects/{project_id}/jobs/{job_id}", response_model=JobResponse)
def get_project_job(
    job_id: int,
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> JobResponse:
    job = repo.get_job(project.workspace_id, project.project_id, job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="ETL job not found.",
        )
    return _to_job_response(job)
