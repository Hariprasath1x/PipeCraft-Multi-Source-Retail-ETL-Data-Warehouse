"""Storage backend abstraction for local development and private Amazon S3."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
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


class StorageConflictError(StorageError, FileExistsError):
    """Raised when a destination object already exists and overwrite=False."""


@dataclass(frozen=True)
class StoredObjectInfo:
    """Metadata describing an object stored in a backend."""

    storage_key: str
    size_bytes: int


@dataclass(frozen=True)
class StoredObjectSummary:
    """Standardized lifecycle metadata for a stored object across backends.

    Attributes:
        storage_key: Normalized relative object key within the backend root/prefix.
        size_bytes: Object size in bytes.
        last_modified: Timezone-aware UTC modification timestamp when provided by
            the backend, or ``None`` if unavailable (never fabricated).
        is_directory: ``False`` for object entries; included for backends that
            distinguish directory entries.
    """

    storage_key: str
    size_bytes: int
    last_modified: datetime | None
    is_directory: bool = False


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
    def validate_storage_prefix(prefix: str) -> str:
        """Validate a relative storage prefix without broadening or allowing traversal."""
        if not isinstance(prefix, str):
            raise ValueError("Invalid storage prefix: prefix must be a string.")
        if prefix == "":
            return ""
        if "\x00" in prefix or "\\" in prefix:
            raise ValueError("Invalid storage prefix: illegal character detected.")
        if prefix.startswith("/"):
            raise ValueError("Invalid storage prefix: leading '/' is not allowed.")
        if "//" in prefix:
            raise ValueError("Invalid storage prefix: empty or malformed prefix path.")
        trailing_slash = prefix.endswith("/")
        trimmed = prefix.rstrip("/")
        if not trimmed:
            raise ValueError("Invalid storage prefix: empty or malformed prefix path.")
        segments = trimmed.split("/")
        if any(seg in {"", ".", ".."} for seg in segments):
            raise ValueError("Invalid storage prefix: path traversal detected.")
        normalized = "/".join(segments)
        return f"{normalized}/" if trailing_slash else normalized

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

    @abstractmethod
    def iter_objects(
        self,
        prefix: str = "",
        *,
        page_size: int = 100,
    ) -> Iterator[StoredObjectSummary]:
        """Lazily iterate stored objects matching `prefix` in bounded pages."""

    @abstractmethod
    def get_metadata(self, storage_key: str) -> StoredObjectSummary:
        """Return standardized metadata for `storage_key` without reading its bytes."""

    @abstractmethod
    def copy_object(
        self,
        source_key: str,
        dest_key: str,
        *,
        overwrite: bool = False,
    ) -> StoredObjectSummary:
        """Copy `source_key` to `dest_key`, refusing overwrite by default."""


from backend.app.storage.s3 import S3StorageBackend  # noqa: E402, F401
