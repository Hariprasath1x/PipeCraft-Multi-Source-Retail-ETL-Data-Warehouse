"""Storage backend abstraction for local development and private Amazon S3."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4


class StorageError(RuntimeError):
    """Base error raised by storage backend operations."""


class StorageObjectNotFoundError(StorageError, FileNotFoundError):
    """Raised when a requested storage key does not exist."""


class StoragePermissionError(StorageError, PermissionError):
    """Raised when the storage backend denies access to an object."""


class TransientStorageError(StorageError):
    """Raised on transient object-storage connectivity, timeout, or 5xx errors."""


@dataclass(frozen=True)
class StoredObjectInfo:
    """Metadata describing an object stored in a backend."""

    storage_key: str
    size_bytes: int


class StorageBackend(ABC):
    """Abstract storage interface so local filesystem and S3 are swappable."""

    @staticmethod
    def validate_storage_key(storage_key: str) -> str:
        """Validate and normalize a relative object key, preventing traversal."""
        if not storage_key or not isinstance(storage_key, str):
            raise ValueError("Invalid storage key: key must be a non-empty string.")
        if "\x00" in storage_key or "\\" in storage_key:
            raise ValueError("Invalid storage key: illegal character detected.")
        cleaned = storage_key.lstrip("/")
        if not cleaned or "//" in cleaned:
            raise ValueError("Invalid storage key: empty or malformed key path.")
        parts = PurePosixPath(cleaned).parts
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError("Invalid storage key: path traversal detected.")
        return "/".join(parts)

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

    def download_to_path(self, storage_key: str, target_path: Path) -> Path:
        """Materialize `storage_key` at `target_path` for path-based readers."""
        data = self.get_bytes(storage_key)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(data)
        return target_path

    @abstractmethod
    def exists(self, storage_key: str) -> bool:
        """Return True if `storage_key` exists."""

    @abstractmethod
    def get_size(self, storage_key: str) -> int:
        """Return stored object size in bytes without downloading its contents."""

    @abstractmethod
    def delete(self, storage_key: str) -> None:
        """Remove `storage_key` if present."""


from backend.app.storage.s3 import S3StorageBackend  # noqa: E402, F401
