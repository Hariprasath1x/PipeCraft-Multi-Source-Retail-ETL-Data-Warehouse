"""Storage backend abstraction for local development and future private S3."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from uuid import uuid4


@dataclass(frozen=True)
class StoredObjectInfo:
    """Metadata describing an object stored in a backend."""

    storage_key: str
    size_bytes: int


class StorageBackend(ABC):
    """Abstract storage interface so local filesystem and S3 are swappable."""

    @staticmethod
    def build_dataset_storage_key(workspace_id: int, project_id: int) -> str:
        """Generate a safe UUID-based storage key (never uses user-provided filenames)."""
        return f"workspaces/{workspace_id}/projects/{project_id}/datasets/{uuid4().hex}.csv"

    @staticmethod
    def build_quarantine_storage_key(
        workspace_id: int,
        project_id: int,
        run_code: str,
        source_name: str,
    ) -> str:
        """Generate a project-scoped storage key for rejected-record CSV artifacts."""
        return (
            f"workspaces/{workspace_id}/projects/{project_id}"
            f"/quarantine/{run_code}/{source_name}_rejected.csv"
        )

    @abstractmethod
    def put_bytes(self, storage_key: str, data: bytes) -> StoredObjectInfo:
        """Persist raw bytes under `storage_key`."""

    @abstractmethod
    def get_bytes(self, storage_key: str) -> bytes:
        """Read raw bytes from `storage_key`."""

    @abstractmethod
    def exists(self, storage_key: str) -> bool:
        """Return True if `storage_key` exists."""

    @abstractmethod
    def get_size(self, storage_key: str) -> int:
        """Return stored object size in bytes without downloading its contents."""

    @abstractmethod
    def delete(self, storage_key: str) -> None:
        """Remove `storage_key` if present."""


class S3StorageBackend(StorageBackend):
    """Placeholder for Phase 5 private Amazon S3 storage using IAM instance roles."""

    def __init__(self, bucket_name: str, region: str) -> None:
        self.bucket_name = bucket_name
        self.region = region

    def put_bytes(self, storage_key: str, data: bytes) -> StoredObjectInfo:
        raise NotImplementedError(
            "S3StorageBackend requires Phase 5 boto3 + private S3 bucket provisioning."
        )

    def get_bytes(self, storage_key: str) -> bytes:
        raise NotImplementedError(
            "S3StorageBackend requires Phase 5 boto3 + private S3 bucket provisioning."
        )

    def exists(self, storage_key: str) -> bool:
        raise NotImplementedError(
            "S3StorageBackend requires Phase 5 boto3 + private S3 bucket provisioning."
        )

    def get_size(self, storage_key: str) -> int:
        raise NotImplementedError(
            "S3StorageBackend requires Phase 5 boto3 + private S3 bucket provisioning."
        )

    def delete(self, storage_key: str) -> None:
        raise NotImplementedError(
            "S3StorageBackend requires Phase 5 boto3 + private S3 bucket provisioning."
        )
