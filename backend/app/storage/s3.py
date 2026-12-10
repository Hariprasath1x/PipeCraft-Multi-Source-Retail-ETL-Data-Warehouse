"""Private Amazon S3 (and S3-compatible) storage backend using boto3."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from backend.app.storage.base import (
    StorageBackend,
    StorageConflictError,
    StorageError,
    StorageObjectNotFoundError,
    StoragePermissionError,
    StoredObjectInfo,
    StoredObjectSummary,
    TransientStorageError,
)

_NOT_FOUND_CODES: frozenset[str] = frozenset({"404", "NoSuchKey", "NotFound"})
_PERMISSION_CODES: frozenset[str] = frozenset({"403", "AccessDenied", "AllAccessDisabled"})
_TRANSIENT_CODES: frozenset[str] = frozenset(
    {"500", "502", "503", "504", "SlowDown", "RequestTimeout", "ServiceUnavailable"}
)
_MAX_S3_SINGLE_COPY_BYTES: int = 5 * 1024 * 1024 * 1024  # 5 GiB AWS S3 CopyObject limit


def _normalize_utc_datetime(value: Any) -> datetime | None:
    """Return a timezone-aware UTC datetime if provided, else None (never fabricated)."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class S3StorageBackend(StorageBackend):
    """Stores dataset and quarantine objects in a private S3 bucket using IAM/default credentials."""

    def __init__(
        self,
        bucket_name: str,
        region: str,
        *,
        endpoint_url: str | None = None,
        prefix: str = "",
        connect_timeout_seconds: int = 5,
        read_timeout_seconds: int = 30,
        max_attempts: int = 3,
        client: Any | None = None,
    ) -> None:
        clean_bucket = bucket_name.strip()
        clean_region = region.strip()
        if not clean_bucket:
            raise ValueError("S3_BUCKET_NAME must be configured when STORAGE_BACKEND=s3.")
        if not clean_region:
            raise ValueError("S3_REGION (or AWS_REGION) must be configured when STORAGE_BACKEND=s3.")

        self.bucket_name = clean_bucket
        self.region = clean_region
        self.endpoint_url = endpoint_url.strip() if endpoint_url and endpoint_url.strip() else None
        clean_prefix = prefix.strip().strip("/")
        self.prefix = f"{clean_prefix}/" if clean_prefix else ""

        if client is not None:
            self._client = client
        else:
            boto_cfg = BotoConfig(
                region_name=self.region,
                connect_timeout=max(1, int(connect_timeout_seconds)),
                read_timeout=max(1, int(read_timeout_seconds)),
                retries={"max_attempts": max(1, int(max_attempts)), "mode": "standard"},
            )
            self._client = boto3.client(
                "s3",
                region_name=self.region,
                endpoint_url=self.endpoint_url,
                config=boto_cfg,
            )

    def _full_key(self, storage_key: str) -> str:
        clean_key = self.validate_storage_key(storage_key)
        return f"{self.prefix}{clean_key}"

    @staticmethod
    def _translate_error(exc: Exception, storage_key: str) -> StorageError:
        if isinstance(exc, ClientError):
            err = exc.response.get("Error", {})
            code = str(err.get("Code", ""))
            status_code = str(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", ""))
            if code in _NOT_FOUND_CODES or status_code == "404":
                return StorageObjectNotFoundError(f"Stored object not found: {storage_key}")
            if code in _PERMISSION_CODES or status_code == "403":
                return StoragePermissionError(
                    f"Access denied for storage object '{storage_key}'."
                )
            if code in _TRANSIENT_CODES or status_code in {"429", "500", "502", "503", "504"}:
                return TransientStorageError(
                    f"Transient S3 error ({code or status_code}) for '{storage_key}'."
                )
            return StorageError(f"S3 operation failed ({code or 'unknown'}) for '{storage_key}'.")

        if isinstance(exc, BotoCoreError):
            return TransientStorageError(
                f"Transient S3 transport error ({type(exc).__name__}) for '{storage_key}'."
            )
        return StorageError(f"Unexpected storage failure ({type(exc).__name__}).")

    def put_bytes(self, storage_key: str, data: bytes) -> StoredObjectInfo:
        clean_key = self.validate_storage_key(storage_key)
        full_key = f"{self.prefix}{clean_key}"
        content_type = "text/csv" if clean_key.endswith(".csv") else "application/octet-stream"
        try:
            self._client.put_object(
                Bucket=self.bucket_name,
                Key=full_key,
                Body=data,
                ContentType=content_type,
                ServerSideEncryption="AES256",
            )
        except (ClientError, BotoCoreError) as exc:
            raise self._translate_error(exc, clean_key) from exc
        return StoredObjectInfo(storage_key=clean_key, size_bytes=len(data))

    def get_bytes(self, storage_key: str) -> bytes:
        full_key = self._full_key(storage_key)
        try:
            resp = self._client.get_object(Bucket=self.bucket_name, Key=full_key)
            body = resp["Body"]
            try:
                return body.read()
            finally:
                close_fn = getattr(body, "close", None)
                if callable(close_fn):
                    close_fn()
        except (ClientError, BotoCoreError) as exc:
            raise self._translate_error(exc, storage_key) from exc

    def download_to_path(self, storage_key: str, target_path: Path) -> Path:
        full_key = self._full_key(storage_key)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            resp = self._client.get_object(Bucket=self.bucket_name, Key=full_key)
            body = resp["Body"]
            try:
                with target_path.open("wb") as dst_f:
                    shutil.copyfileobj(body, dst_f, length=64 * 1024)
            finally:
                close_fn = getattr(body, "close", None)
                if callable(close_fn):
                    close_fn()
        except (ClientError, BotoCoreError) as exc:
            if target_path.exists():
                target_path.unlink()
            raise self._translate_error(exc, storage_key) from exc
        return target_path

    def exists(self, storage_key: str) -> bool:
        full_key = self._full_key(storage_key)
        try:
            self._client.head_object(Bucket=self.bucket_name, Key=full_key)
            return True
        except (ClientError, BotoCoreError) as exc:
            translated = self._translate_error(exc, storage_key)
            if isinstance(translated, StorageObjectNotFoundError):
                return False
            raise translated from exc

    def get_size(self, storage_key: str) -> int:
        full_key = self._full_key(storage_key)
        try:
            resp = self._client.head_object(Bucket=self.bucket_name, Key=full_key)
            return int(resp["ContentLength"])
        except (ClientError, BotoCoreError) as exc:
            raise self._translate_error(exc, storage_key) from exc

    def delete(self, storage_key: str) -> None:
        full_key = self._full_key(storage_key)
        try:
            self._client.delete_object(Bucket=self.bucket_name, Key=full_key)
        except (ClientError, BotoCoreError) as exc:
            translated = self._translate_error(exc, storage_key)
            if isinstance(translated, StorageObjectNotFoundError):
                return None
            raise translated from exc

    def iter_objects(
        self,
        prefix: str = "",
        *,
        page_size: int = 100,
    ) -> Iterator[StoredObjectSummary]:
        """Lazily iterate S3 objects matching `prefix` using bounded list_objects_v2 pages."""
        if page_size < 1:
            raise ValueError("page_size must be at least 1.")
        clean_prefix = self.validate_storage_prefix(prefix)
        full_prefix = f"{self.prefix}{clean_prefix}"
        continuation_token: str | None = None

        while True:
            request_kwargs: dict[str, Any] = {
                "Bucket": self.bucket_name,
                "Prefix": full_prefix,
                "MaxKeys": page_size,
            }
            if continuation_token is not None:
                request_kwargs["ContinuationToken"] = continuation_token

            try:
                resp = self._client.list_objects_v2(**request_kwargs)
            except (ClientError, BotoCoreError) as exc:
                raise self._translate_error(exc, clean_prefix or "<root>") from exc

            for item in resp.get("Contents", []):
                raw_key = str(item.get("Key", ""))
                if self.prefix:
                    if not raw_key.startswith(self.prefix):
                        continue
                    rel_key = raw_key[len(self.prefix) :]
                else:
                    rel_key = raw_key
                if not rel_key or rel_key.endswith("/"):
                    continue
                yield StoredObjectSummary(
                    storage_key=rel_key,
                    size_bytes=int(item["Size"]),
                    last_modified=_normalize_utc_datetime(item.get("LastModified")),
                    is_directory=False,
                )

            if not resp.get("IsTruncated"):
                break
            continuation_token = resp.get("NextContinuationToken")
            if not continuation_token:
                break

    def get_metadata(self, storage_key: str) -> StoredObjectSummary:
        """Return size and UTC LastModified via S3 head_object without reading bytes."""
        clean_key = self.validate_storage_key(storage_key)
        full_key = f"{self.prefix}{clean_key}"
        try:
            resp = self._client.head_object(Bucket=self.bucket_name, Key=full_key)
        except (ClientError, BotoCoreError) as exc:
            raise self._translate_error(exc, clean_key) from exc

        return StoredObjectSummary(
            storage_key=clean_key,
            size_bytes=int(resp["ContentLength"]),
            last_modified=_normalize_utc_datetime(resp.get("LastModified")),
            is_directory=False,
        )

    def copy_object(
        self,
        source_key: str,
        dest_key: str,
        *,
        overwrite: bool = False,
    ) -> StoredObjectSummary:
        """Server-side copy within the configured S3 bucket, preserving source on failure.

        Limitations:
        - ``overwrite=False`` uses a pre-copy ``head_object`` existence check before
          issuing ``copy_object`` (check-then-copy). It is best-effort against
          concurrent external writers because conditional ``IfNoneMatch`` on
          ``CopyObject`` is not uniformly supported across S3-compatible providers;
          cleanup callers must hold cooperative external coordination (e.g. a
          PostgreSQL advisory lock) and fail closed when coordination cannot be
          acquired.
        - Single-request S3 ``CopyObject`` supports objects up to 5 GiB; objects
          exceeding 5 GiB fail fast without modifying source or destination.
        """
        clean_src = self.validate_storage_key(source_key)
        clean_dst = self.validate_storage_key(dest_key)
        if clean_src == clean_dst:
            raise ValueError("Source and destination storage keys must be different.")

        src_meta = self.get_metadata(clean_src)
        if src_meta.size_bytes > _MAX_S3_SINGLE_COPY_BYTES:
            raise StorageError(
                f"Source object '{clean_src}' ({src_meta.size_bytes} bytes) exceeds "
                f"the 5 GiB single-request S3 CopyObject limit; multipart copy is not enabled."
            )
        if not overwrite and self.exists(clean_dst):
            raise StorageConflictError(
                f"Destination storage object already exists: {clean_dst}"
            )

        full_src = f"{self.prefix}{clean_src}"
        full_dst = f"{self.prefix}{clean_dst}"
        try:
            self._client.copy_object(
                Bucket=self.bucket_name,
                CopySource={"Bucket": self.bucket_name, "Key": full_src},
                Key=full_dst,
                ServerSideEncryption="AES256",
            )
        except (ClientError, BotoCoreError) as exc:
            raise self._translate_error(exc, clean_dst) from exc

        dst_meta = self.get_metadata(clean_dst)
        if dst_meta.size_bytes != src_meta.size_bytes:
            if not overwrite:
                try:
                    self.delete(clean_dst)
                except StorageError:
                    pass
            raise StorageError(
                f"Copied object size mismatch for '{clean_dst}': "
                f"expected {src_meta.size_bytes}, got {dst_meta.size_bytes}."
            )
        return dst_meta
