"""Pydantic schemas for dataset uploads, inspection, preview, and column mapping."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

DatasetType = Literal["products", "customers", "orders"]
DatasetStatus = Literal["pending_upload", "uploaded", "mapped", "invalid"]


class UploadUrlRequest(BaseModel):
    dataset_type: DatasetType
    filename: str = Field(min_length=1, max_length=255)
    file_size_bytes: int = Field(gt=0)


class UploadUrlResponse(BaseModel):
    upload_token: str
    upload_url: str
    storage_key: str
    expires_in_seconds: int
    max_size_bytes: int


class ConfirmUploadRequest(BaseModel):
    upload_token: str = Field(min_length=1)
    dataset_type: DatasetType
    original_filename: str = Field(min_length=1, max_length=255)


class ColumnProfile(BaseModel):
    name: str
    detected_type: str
    empty_count: int


class CanonicalFieldSpec(BaseModel):
    field_name: str
    required: bool
    expected_type: str


class DatasetResponse(BaseModel):
    dataset_id: int
    workspace_id: int
    project_id: int
    dataset_type: DatasetType
    original_filename: str
    file_size_bytes: int
    row_count: int
    status: DatasetStatus
    detected_columns: list[ColumnProfile]
    duplicate_columns: list[str]
    column_mapping: dict[str, str]
    created_at: datetime


class DatasetPreviewResponse(BaseModel):
    dataset_id: int
    dataset_type: DatasetType
    original_filename: str
    total_row_count: int
    detected_columns: list[ColumnProfile]
    duplicate_columns: list[str]
    sample_records: list[dict[str, Any]]
    canonical_fields: list[CanonicalFieldSpec]
    suggested_mapping: dict[str, str]
    current_mapping: dict[str, str]


class ColumnMappingRequest(BaseModel):
    mapping: dict[str, str] = Field(
        description="Mapping of canonical_field -> uploaded_csv_column_name"
    )


class ColumnMappingResponse(BaseModel):
    dataset_id: int
    status: DatasetStatus
    mapping: dict[str, str]
    missing_required_fields: list[str]
    warnings: list[str]
