"""Pydantic schemas for asynchronous ETL job submission and monitoring."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from backend.app.schemas.projects import JobStatus

ExecutionMode = Literal["full", "incremental"]
DatasetScope = Literal["all", "products", "customers", "orders"]


class CreateJobRequest(BaseModel):
    execution_mode: ExecutionMode = "incremental"
    dataset_scope: DatasetScope = "all"


class JobResponse(BaseModel):
    job_id: int
    workspace_id: int
    project_id: int
    run_id: int | None
    execution_mode: ExecutionMode
    dataset_scope: DatasetScope = "all"
    status: JobStatus
    current_stage: str
    records_processed: int
    records_accepted: int
    records_rejected: int
    error_message: str | None
    attempt_count: int
    max_attempts: int
    worker_heartbeat_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
