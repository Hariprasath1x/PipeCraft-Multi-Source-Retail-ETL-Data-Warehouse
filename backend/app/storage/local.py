"""Local filesystem storage backend with strict path-traversal prevention."""

from __future__ import annotations

import shutil
from pathlib import Path

from backend.app.storage.base import (
    StorageBackend,
    StorageObjectNotFoundError,
    StoredObjectInfo,
)


class LocalStorageBackend(StorageBackend):
    """Stores uploaded datasets on the local filesystem under a confined root directory."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, storage_key: str) -> Path:
        clean_key = self.validate_storage_key(storage_key)
        resolved = (self.root_dir / clean_key).resolve()
        if not resolved.is_relative_to(self.root_dir):
            raise ValueError("Invalid storage key: path traversal detected.")
        return resolved

    def put_bytes(self, storage_key: str, data: bytes) -> StoredObjectInfo:
        clean_key = self.validate_storage_key(storage_key)
        target = self._safe_path(clean_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return StoredObjectInfo(storage_key=clean_key, size_bytes=len(data))

    def get_bytes(self, storage_key: str) -> bytes:
        target = self._safe_path(storage_key)
        if not target.is_file():
            raise StorageObjectNotFoundError(f"Stored object not found: {storage_key}")
        return target.read_bytes()

    def download_to_path(self, storage_key: str, target_path: Path) -> Path:
        source = self._safe_path(storage_key)
        if not source.is_file():
            raise StorageObjectNotFoundError(f"Stored object not found: {storage_key}")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as src_f, target_path.open("wb") as dst_f:
            shutil.copyfileobj(src_f, dst_f, length=64 * 1024)
        return target_path

    def exists(self, storage_key: str) -> bool:
        target = self._safe_path(storage_key)
        return target.is_file()

    def get_size(self, storage_key: str) -> int:
        target = self._safe_path(storage_key)
        if not target.is_file():
            raise StorageObjectNotFoundError(f"Stored object not found: {storage_key}")
        return target.stat().st_size

    def delete(self, storage_key: str) -> None:
        target = self._safe_path(storage_key)
        if target.is_file():
            target.unlink()
