"""Local filesystem storage backend with strict path-traversal prevention."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from backend.app.storage.base import (
    StorageBackend,
    StorageConflictError,
    StorageError,
    StorageObjectNotFoundError,
    StoragePermissionError,
    StoredObjectInfo,
    StoredObjectSummary,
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

    def iter_objects(
        self,
        prefix: str = "",
        *,
        page_size: int = 100,
    ) -> Iterator[StoredObjectSummary]:
        """Lazily walk local storage under `prefix` without loading the tree into memory."""
        if page_size < 1:
            raise ValueError("page_size must be at least 1.")
        clean_prefix = self.validate_storage_prefix(prefix)

        if clean_prefix == "":
            search_root = self.root_dir
            name_prefix = ""
        elif clean_prefix.endswith("/"):
            search_root = (self.root_dir / clean_prefix.rstrip("/")).resolve()
            name_prefix = ""
        else:
            rel_dir, _, name_prefix = clean_prefix.rpartition("/")
            search_root = (self.root_dir / rel_dir).resolve() if rel_dir else self.root_dir

        if not search_root.is_relative_to(self.root_dir):
            raise ValueError("Invalid storage prefix: path traversal detected.")
        if not search_root.exists() or not search_root.is_dir():
            return

        def _on_walk_error(err: OSError) -> None:
            if isinstance(err, PermissionError):
                raise StoragePermissionError(
                    f"Access denied while listing prefix '{clean_prefix}': {err}"
                ) from err
            raise StorageError(
                f"Local storage listing failed for prefix '{clean_prefix}': {err}"
            ) from err

        for dirpath, dirnames, filenames in os.walk(
            search_root,
            followlinks=False,
            onerror=_on_walk_error,
        ):
            dirnames.sort()
            filenames.sort()
            if dirpath == str(search_root) and name_prefix:
                dirnames[:] = [d for d in dirnames if d.startswith(name_prefix)]
                filenames = [f for f in filenames if f.startswith(name_prefix)]

            for fname in filenames:
                candidate = Path(dirpath) / fname
                if candidate.is_symlink():
                    continue
                resolved = candidate.resolve()
                if not resolved.is_relative_to(self.root_dir):
                    continue
                rel_key = resolved.relative_to(self.root_dir).as_posix()
                if clean_prefix and not rel_key.startswith(clean_prefix):
                    continue
                try:
                    stat_res = resolved.stat()
                except FileNotFoundError:
                    continue
                except PermissionError as exc:
                    raise StoragePermissionError(
                        f"Access denied for storage object '{rel_key}'."
                    ) from exc
                if not resolved.is_file():
                    continue
                yield StoredObjectSummary(
                    storage_key=rel_key,
                    size_bytes=stat_res.st_size,
                    last_modified=datetime.fromtimestamp(stat_res.st_mtime, tz=timezone.utc),
                    is_directory=False,
                )

    def get_metadata(self, storage_key: str) -> StoredObjectSummary:
        """Return size and UTC mtime for a local file without reading its bytes."""
        clean_key = self.validate_storage_key(storage_key)
        target = self._safe_path(clean_key)
        try:
            stat_res = target.stat()
        except FileNotFoundError as exc:
            raise StorageObjectNotFoundError(f"Stored object not found: {storage_key}") from exc
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Access denied for storage object '{clean_key}'."
            ) from exc
        except OSError as exc:
            raise StorageError(
                f"Local storage metadata lookup failed for '{clean_key}': {exc}"
            ) from exc
        if not target.is_file():
            raise StorageObjectNotFoundError(f"Stored object not found: {storage_key}")
        return StoredObjectSummary(
            storage_key=clean_key,
            size_bytes=stat_res.st_size,
            last_modified=datetime.fromtimestamp(stat_res.st_mtime, tz=timezone.utc),
            is_directory=False,
        )

    def copy_object(
        self,
        source_key: str,
        dest_key: str,
        *,
        overwrite: bool = False,
    ) -> StoredObjectSummary:
        """Copy a local file via a staged temp file, preserving source on any failure."""
        clean_src = self.validate_storage_key(source_key)
        clean_dst = self.validate_storage_key(dest_key)
        if clean_src == clean_dst:
            raise ValueError("Source and destination storage keys must be different.")

        src_meta = self.get_metadata(clean_src)
        src_path = self._safe_path(clean_src)
        dst_path = self._safe_path(clean_dst)

        if not overwrite and dst_path.exists():
            raise StorageConflictError(
                f"Destination storage object already exists: {clean_dst}"
            )

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        if not dst_path.parent.resolve().is_relative_to(self.root_dir):
            raise ValueError("Invalid storage key: path traversal detected.")
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=dst_path.parent,
                prefix=".pipecraft_copy_",
                delete=False,
            ) as tmp_f:
                tmp_path = Path(tmp_f.name)
                with src_path.open("rb") as src_f:
                    shutil.copyfileobj(src_f, tmp_f, length=64 * 1024)

            copied_size = tmp_path.stat().st_size
            if copied_size != src_meta.size_bytes:
                raise StorageError(
                    f"Copied object size mismatch for '{clean_dst}': "
                    f"expected {src_meta.size_bytes}, got {copied_size}."
                )
            if overwrite:
                os.replace(tmp_path, dst_path)
                tmp_path = None
            else:
                try:
                    os.link(tmp_path, dst_path)
                except FileExistsError as exc:
                    raise StorageConflictError(
                        f"Destination storage object already exists: {clean_dst}"
                    ) from exc
                except PermissionError as exc:
                    raise StoragePermissionError(
                        f"Access denied while publishing '{clean_dst}': {exc}"
                    ) from exc
                except OSError as exc:
                    raise StorageError(
                        f"Atomic no-overwrite publication failed for '{clean_dst}': {exc}"
                    ) from exc
        except StorageError:
            raise
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Access denied while copying '{clean_src}' to '{clean_dst}'."
            ) from exc
        except OSError as exc:
            raise StorageError(
                f"Local storage copy failed from '{clean_src}' to '{clean_dst}': {exc}"
            ) from exc
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        dst_meta = self.get_metadata(clean_dst)
        if dst_meta.size_bytes != src_meta.size_bytes:
            raise StorageError(
                f"Copied object size mismatch for '{clean_dst}': "
                f"expected {src_meta.size_bytes}, got {dst_meta.size_bytes}."
            )
        return dst_meta
