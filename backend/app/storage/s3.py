"""Private Amazon S3 (and S3-compatible) storage backend using boto3."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from backend.app.storage.base import (
    StorageBackend,
    StorageError,
    StorageObjectNotFoundError,
    StoragePermissionError,
    StoredObjectInfo,
    TransientStorageError,
)

_NOT_FOUND_CODES: frozenset[str] = frozenset({"404", "NoSuchKey", "NotFound"})
_PERMISSION_CODES: frozenset[str] = frozenset({"403", "AccessDenied", "AllAccessDisabled"})
_TRANSIENT_CODES: frozenset[str] = frozenset(
    {"500", "502", "503", "504", "SlowDown", "RequestTimeout", "ServiceUnavailable"}
)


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
