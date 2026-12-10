"""FastAPI dependencies for configuration, storage, repository, and authorization."""

from __future__ import annotations

from functools import lru_cache

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.app.config import BackendSettings, get_backend_settings
from backend.app.repositories.platform_repo import (
    InMemoryPlatformRepository,
    PlatformRepository,
    ProjectRecord,
    SqlAlchemyPlatformRepository,
    UserRecord,
)
from backend.app.services.auth_service import decode_access_token
from backend.app.storage.base import S3StorageBackend, StorageBackend
from backend.app.storage.local import LocalStorageBackend
from src.db.connection import get_engine

_bearer_scheme = HTTPBearer(auto_error=False)


@lru_cache(maxsize=1)
def _singleton_memory_repo() -> InMemoryPlatformRepository:
    return InMemoryPlatformRepository()


@lru_cache(maxsize=1)
def _singleton_postgres_repo() -> SqlAlchemyPlatformRepository:
    return SqlAlchemyPlatformRepository(get_engine(use_test_db=False))


@lru_cache(maxsize=4)
def _singleton_s3_storage(
    bucket_name: str,
    region: str,
    endpoint_url: str | None,
    prefix: str,
) -> S3StorageBackend:
    return S3StorageBackend(
        bucket_name=bucket_name,
        region=region,
        endpoint_url=endpoint_url,
        prefix=prefix,
    )


def get_settings_dep() -> BackendSettings:
    return get_backend_settings()


def get_platform_repo(
    settings: BackendSettings = Depends(get_settings_dep),
) -> PlatformRepository:
    if settings.platform_persistence == "memory":
        return _singleton_memory_repo()
    if settings.platform_persistence == "postgres":
        return _singleton_postgres_repo()
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=f"Unsupported PLATFORM_PERSISTENCE mode: {settings.platform_persistence}",
    )


def get_storage_backend(
    settings: BackendSettings = Depends(get_settings_dep),
) -> StorageBackend:
    if settings.storage_backend == "local":
        return LocalStorageBackend(settings.local_storage_dir)
    if settings.storage_backend == "s3":
        return _singleton_s3_storage(
            settings.s3_bucket_name,
            settings.s3_region,
            settings.s3_endpoint_url,
            settings.s3_key_prefix,
        )
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=f"Unsupported storage backend: {settings.storage_backend}",
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: BackendSettings = Depends(get_settings_dep),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> UserRecord:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    try:
        payload = decode_access_token(credentials.credentials, settings)
        user_id = int(payload["sub"])
        token_ws_id = int(payload["workspace_id"])
    except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
        ) from exc

    user = repo.get_user_by_id(user_id)
    if user is None or user.workspace_id != token_ws_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user session.",
        )
    return user


def require_project_access(
    project_id: int,
    current_user: UserRecord = Depends(get_current_user),
    repo: PlatformRepository = Depends(get_platform_repo),
) -> ProjectRecord:
    """Verify the requested project exists and belongs to the user's workspace."""
    project = repo.get_project(current_user.workspace_id, project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )
    return project
