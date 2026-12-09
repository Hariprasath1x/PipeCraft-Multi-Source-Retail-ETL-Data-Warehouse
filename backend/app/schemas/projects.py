"""Pydantic schemas for projects and dashboard summary."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

JobStatus = Literal[
    "queued",
    "validating",
    "extracting",
    "transforming",
    "loading",
    "completed",
    "failed",
]


class CreateProjectRequest(BaseModel):
    name: str = Field(min_length=3, max_length=100)
    description: str | None = Field(default=None, max_length=300)


class ProjectResponse(BaseModel):
    project_id: int
    workspace_id: int
    name: str
    description: str | None
    dataset_count: int
    last_run_status: JobStatus | None
    last_run_at: datetime | None
    created_at: datetime


class PipelineRunSummaryResponse(BaseModel):
    run_id: int
    run_code: str
    project_id: int
    project_name: str
    execution_mode: Literal["full", "incremental"]
    status: JobStatus
    current_stage: str | None
    records_processed: int
    records_accepted: int
    records_rejected: int
    started_at: datetime
    finished_at: datetime | None
    error_message: str | None


class DashboardSummaryResponse(BaseModel):
    total_runs: int
    successful_runs: int
    failed_runs: int
    total_records_processed: int
    total_records_rejected: int
    latest_status: JobStatus | None
    recent_runs: list[PipelineRunSummaryResponse]
    recent_projects: list[ProjectResponse]
