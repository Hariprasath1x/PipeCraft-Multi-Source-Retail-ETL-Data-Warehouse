"""Pydantic schemas for project-scoped Data Quality and quarantine APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

SourceName = Literal["products", "customers", "orders"]


class QualitySourceSummary(BaseModel):
    source_name: SourceName
    input_count: int
    valid_count: int
    rejected_count: int
    rejection_rate_pct: float
    rejection_summary: dict[str, int]
    has_artifact: bool


class QualityRunOverview(BaseModel):
    run_id: int
    run_code: str | None
    run_mode: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    records_extracted: int
    records_loaded: int
    records_rejected: int
    error_message: str | None
    sources: list[QualitySourceSummary]


class RejectedRecordItem(BaseModel):
    rejected_id: int
    source_name: SourceName
    row_number: int
    raw_record: dict[str, Any]
    rejection_reasons: list[str]
    created_at: datetime


class PaginatedRejectedRecords(BaseModel):
    items: list[RejectedRecordItem]
    total: int
    page: int
    page_size: int
    total_pages: int
