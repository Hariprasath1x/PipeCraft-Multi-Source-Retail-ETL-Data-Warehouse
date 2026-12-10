"""Local filesystem storage backend with strict path-traversal prevention."""

from __future__ import annotations

from pathlib import Path

from backend.app.storage.base import StorageBackend, StoredObjectInfo


class LocalStorageBackend(StorageBackend):
    """Stores uploaded datasets on the local filesystem under a confined root directory."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, storage_key: str) -> Path:
        clean_key = storage_key.lstrip("/")
        resolved = (self.root_dir / clean_key).resolve()
        if not resolved.is_relative_to(self.root_dir):
            raise ValueError("Invalid storage key: path traversal detected.")
        return resolved

    def put_bytes(self, storage_key: str, data: bytes) -> StoredObjectInfo:
        target = self._safe_path(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return StoredObjectInfo(storage_key=storage_key, size_bytes=len(data))

    def get_bytes(self, storage_key: str) -> bytes:
        target = self._safe_path(storage_key)
        if not target.exists():
            raise FileNotFoundError(f"Stored object not found: {storage_key}")
        return target.read_bytes()

    def exists(self, storage_key: str) -> bool:
        target = self._safe_path(storage_key)
        return target.is_file()

    def get_size(self, storage_key: str) -> int:
        target = self._safe_path(storage_key)
        if not target.is_file():
            raise FileNotFoundError(f"Stored object not found: {storage_key}")
        return target.stat().st_size

    def delete(self, storage_key: str) -> None:
        target = self._safe_path(storage_key)
        if target.is_file():
            target.unlink()
