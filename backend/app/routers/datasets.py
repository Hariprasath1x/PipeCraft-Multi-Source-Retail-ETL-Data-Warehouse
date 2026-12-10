"""Dataset upload, inspection, preview, and column-mapping endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from backend.app.config import BackendSettings
from backend.app.dependencies import (
    get_current_user,
    get_platform_repo,
    get_settings_dep,
    get_storage_backend,
    require_project_access,
)
from backend.app.repositories.platform_repo import (
    DatasetRecord,
    PendingUploadRecord,
    PlatformRepository,
    ProjectRecord,
    UploadAlreadyReceivedError,
    UploadInProgressError,
    UploadTokenConsumedError,
    UploadTokenExpiredError,
    UserRecord,
)
from backend.app.schemas.datasets import (
    ColumnMappingRequest,
    ColumnMappingResponse,
    ConfirmUploadRequest,
    DatasetPreviewResponse,
    DatasetResponse,
    UploadUrlRequest,
    UploadUrlResponse,
)
from backend.app.services.csv_inspector import (
    CANONICAL_CONTRACTS,
    CSVInspectionError,
    inspect_csv_bytes,
    validate_column_mapping,
)
from backend.app.storage.base import StorageBackend

router = APIRouter(tags=["datasets"])

UPLOAD_TOKEN_TTL_SECONDS = 900
UPLOAD_CHUNK_SIZE = 64 * 1024


def _to_dataset_response(ds: DatasetRecord) -> DatasetResponse:
    return DatasetResponse(
        dataset_id=ds.dataset_id,
        workspace_id=ds.workspace_id,
        project_id=ds.project_id,
        dataset_type=ds.dataset_type,
        original_filename=ds.original_filename,
        file_size_bytes=ds.file_size_bytes,
        row_count=ds.row_count,
        status=ds.status,
        detected_columns=ds.detected_columns,
        duplicate_columns=ds.duplicate_columns,
        column_mapping=ds.column_mapping,
        created_at=ds.created_at,
    )


@router.post(
    "/projects/{project_id}/datasets/upload-url",
    response_model=UploadUrlResponse,
)
def create_upload_url(
    payload: UploadUrlRequest,
    project: ProjectRecord = Depends(require_project_access),
    settings: BackendSettings = Depends(get_settings_dep),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> UploadUrlResponse:
    if Path(payload.filename).suffix.lower() != ".csv":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .csv files are supported.",
        )

    if payload.file_size_bytes > settings.max_upload_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {settings.max_upload_size_bytes} bytes.",
        )

    upload_token = uuid4().hex
    storage_key = StorageBackend.build_dataset_storage_key(
        project.workspace_id, project.project_id
    )
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=UPLOAD_TOKEN_TTL_SECONDS)

    repo.create_pending_upload(
        PendingUploadRecord(
            upload_token=upload_token,
            workspace_id=project.workspace_id,
            project_id=project.project_id,
            dataset_type=payload.dataset_type,
            original_filename=Path(payload.filename).name,
            storage_key=storage_key,
            declared_size_bytes=payload.file_size_bytes,
            expires_at=expires_at,
        )
    )

    return UploadUrlResponse(
        upload_token=upload_token,
        upload_url=f"/api/v1/projects/{project.project_id}/datasets/upload/{upload_token}",
        storage_key=storage_key,
        expires_in_seconds=UPLOAD_TOKEN_TTL_SECONDS,
        max_size_bytes=settings.max_upload_size_bytes,
    )


@router.put("/projects/{project_id}/datasets/upload/{upload_token}")
async def upload_local_dataset_file(
    upload_token: str,
    file: UploadFile = File(...),
    project: ProjectRecord = Depends(require_project_access),
    settings: BackendSettings = Depends(get_settings_dep),
    repo: PlatformRepository = Depends(get_platform_repo),
    storage: StorageBackend = Depends(get_storage_backend),
) -> dict[str, int | str]:
    try:
        try:
            pending = repo.reserve_pending_upload(
                project.workspace_id, project.project_id, upload_token
            )
        except UploadTokenConsumedError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
            ) from exc
        except UploadTokenExpiredError as exc:
            raise HTTPException(
                status_code=status.HTTP_410_GONE, detail=str(exc)
            ) from exc
        except (UploadInProgressError, UploadAlreadyReceivedError) as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc

        completed = False
        try:
            buffer = bytearray()
            max_bytes = settings.max_upload_size_bytes
            while True:
                remaining_cap = (max_bytes - len(buffer)) + 1
                chunk = await file.read(min(UPLOAD_CHUNK_SIZE, remaining_cap))
                if not chunk:
                    break
                buffer.extend(chunk)
                if len(buffer) > max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail="Uploaded file exceeds maximum allowed size.",
                    )

            if len(buffer) == 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded CSV is empty."
                )

            stored = storage.put_bytes(pending.storage_key, bytes(buffer))
            marked = repo.mark_upload_received(
                project.workspace_id,
                project.project_id,
                upload_token,
                stored.size_bytes,
                require_reserved=True,
            )
            if not marked:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Upload reservation is no longer active.",
                )
            completed = True
            return {"upload_token": upload_token, "size_bytes": stored.size_bytes}
        finally:
            if not completed:
                storage.delete(pending.storage_key)
                repo.release_upload_reservation(
                    project.workspace_id, project.project_id, upload_token
                )
    finally:
        await file.close()


@router.post(
    "/projects/{project_id}/datasets/confirm",
    response_model=DatasetResponse,
    status_code=status.HTTP_201_CREATED,
)
def confirm_dataset_upload(
    payload: ConfirmUploadRequest,
    project: ProjectRecord = Depends(require_project_access),
    current_user: UserRecord = Depends(get_current_user),
    settings: BackendSettings = Depends(get_settings_dep),
    repo: PlatformRepository = Depends(get_platform_repo),
    storage: StorageBackend = Depends(get_storage_backend),
) -> DatasetResponse:
    pending = repo.get_pending_upload(
        project.workspace_id, project.project_id, payload.upload_token
    )
    if pending is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Upload token not found.")

    if datetime.now(timezone.utc) > pending.expires_at:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Upload token expired.")

    if pending.uploaded_size_bytes is None or pending.uploaded_size_bytes < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file has not been received for this token.",
        )

    if pending.uploaded_size_bytes > settings.max_upload_size_bytes:
        storage.delete(pending.storage_key)
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Uploaded file exceeds maximum allowed size.",
        )

    if pending.uploaded_size_bytes != pending.declared_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file size does not match declared size.",
        )

    if not storage.exists(pending.storage_key):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file object was not found in storage.",
        )

    actual_size = storage.get_size(pending.storage_key)
    if actual_size > settings.max_upload_size_bytes:
        storage.delete(pending.storage_key)
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Uploaded file exceeds maximum allowed size.",
        )
    if actual_size != pending.uploaded_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Stored file size does not match recorded upload size.",
        )

    raw_bytes = storage.get_bytes(pending.storage_key)

    try:
        inspection = inspect_csv_bytes(raw_bytes, pending.dataset_type)
    except CSVInspectionError as exc:
        storage.delete(pending.storage_key)
        repo.delete_pending_upload(project.workspace_id, project.project_id, payload.upload_token)
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    record = DatasetRecord(
        dataset_id=0,
        workspace_id=project.workspace_id,
        project_id=project.project_id,
        dataset_type=pending.dataset_type,
        original_filename=Path(payload.original_filename).name,
        storage_key=pending.storage_key,
        file_size_bytes=len(raw_bytes),
        row_count=inspection.row_count,
        status="uploaded",
        detected_columns=inspection.detected_columns,
        duplicate_columns=inspection.duplicate_columns,
        sample_records=inspection.sample_records,
        suggested_mapping=inspection.suggested_mapping,
    )
    try:
        dataset = repo.consume_pending_upload_and_create_dataset(
            project.workspace_id,
            project.project_id,
            payload.upload_token,
            record,
            user_id=current_user.user_id,
        )
    except UploadTokenExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except UploadTokenConsumedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _to_dataset_response(dataset)


@router.get("/projects/{project_id}/datasets", response_model=list[DatasetResponse])
def list_project_datasets(
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> list[DatasetResponse]:
    return [
        _to_dataset_response(ds)
        for ds in repo.list_datasets(project.workspace_id, project.project_id)
    ]


@router.get(
    "/projects/{project_id}/datasets/{dataset_id}/preview",
    response_model=DatasetPreviewResponse,
)
def preview_dataset(
    dataset_id: int,
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> DatasetPreviewResponse:
    ds = repo.get_dataset(project.workspace_id, project.project_id, dataset_id)
    if ds is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found.")

    return DatasetPreviewResponse(
        dataset_id=ds.dataset_id,
        dataset_type=ds.dataset_type,
        original_filename=ds.original_filename,
        total_row_count=ds.row_count,
        detected_columns=ds.detected_columns,
        duplicate_columns=ds.duplicate_columns,
        sample_records=ds.sample_records,
        canonical_fields=CANONICAL_CONTRACTS[ds.dataset_type],
        suggested_mapping=ds.suggested_mapping,
        current_mapping=ds.column_mapping,
    )


@router.post(
    "/projects/{project_id}/datasets/{dataset_id}/mapping",
    response_model=ColumnMappingResponse,
)
def save_dataset_mapping(
    dataset_id: int,
    payload: ColumnMappingRequest,
    project: ProjectRecord = Depends(require_project_access),
    current_user: UserRecord = Depends(get_current_user),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> ColumnMappingResponse:
    ds = repo.get_dataset(project.workspace_id, project.project_id, dataset_id)
    if ds is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found.")

    uploaded_cols = [col.name for col in ds.detected_columns]
    try:
        missing_required, warnings = validate_column_mapping(
            ds.dataset_type, uploaded_cols, payload.mapping
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    new_status = "mapped" if not missing_required else "uploaded"
    updated = repo.update_dataset_mapping(
        project.workspace_id, project.project_id, dataset_id, payload.mapping, new_status
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found.")
    repo.record_audit_log(
        project.workspace_id,
        current_user.user_id,
        "dataset.mapped",
        "dataset",
        str(dataset_id),
    )
    return ColumnMappingResponse(
        dataset_id=dataset_id,
        status=new_status,
        mapping=payload.mapping,
        missing_required_fields=missing_required,
        warnings=warnings,
    )
