"""Tests for STR-02 Phase 1 storage lifecycle abstraction and config isolation."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import BotoCoreError, ClientError

from backend.app.config import BackendSettings, StorageSettings
from backend.app.storage.base import (
    S3StorageBackend,
    StorageBackend,
    StorageConflictError,
    StorageError,
    StorageObjectNotFoundError,
    StoragePermissionError,
    StoredObjectSummary,
    TransientStorageError,
)
from backend.app.storage.local import LocalStorageBackend


def _client_error(code: str, status: int) -> ClientError:
    return ClientError(
        error_response={
            "Error": {"Code": code, "Message": f"Mock {code}"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        operation_name="S3Op",
    )


class _LifecycleFakeS3Client:
    """In-memory mock of boto3 S3 client supporting list_objects_v2 pagination and copy_object."""

    def __init__(self, *, omit_last_modified: bool = False) -> None:
        self.objects: dict[tuple[str, str], dict[str, object]] = {}
        self.list_calls: list[dict[str, object]] = []
        self.omit_last_modified = omit_last_modified

    def put_object(self, **kwargs: object) -> dict[str, object]:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        body = bytes(kwargs["Body"])  # type: ignore[arg-type]
        self.objects[(bucket, key)] = {
            "Body": body,
            "ContentType": kwargs.get("ContentType"),
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
            "LastModified": datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc),
        }
        return {"ETag": '"mock"'}

    def get_object(self, **kwargs: object) -> dict[str, object]:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        obj = self.objects.get((bucket, key))
        if obj is None:
            raise _client_error("NoSuchKey", 404)
        return {"Body": io.BytesIO(obj["Body"])}  # type: ignore[arg-type]

    def head_object(self, **kwargs: object) -> dict[str, object]:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        obj = self.objects.get((bucket, key))
        if obj is None:
            raise _client_error("404", 404)
        resp: dict[str, object] = {"ContentLength": len(obj["Body"])}  # type: ignore[arg-type]
        if not self.omit_last_modified:
            resp["LastModified"] = obj["LastModified"]
        return resp

    def delete_object(self, **kwargs: object) -> dict[str, object]:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        self.objects.pop((bucket, key), None)
        return {}

    def list_objects_v2(self, **kwargs: object) -> dict[str, object]:
        self.list_calls.append(dict(kwargs))
        bucket = str(kwargs["Bucket"])
        prefix = str(kwargs.get("Prefix", ""))
        max_keys = int(kwargs.get("MaxKeys", 1000))
        token = kwargs.get("ContinuationToken")
        start_idx = int(str(token)) if token is not None else 0

        matching = sorted(
            (key, entry)
            for (b, key), entry in self.objects.items()
            if b == bucket and key.startswith(prefix)
        )
        page_items = matching[start_idx : start_idx + max_keys]
        next_idx = start_idx + len(page_items)
        is_truncated = next_idx < len(matching)

        contents: list[dict[str, object]] = []
        for key, entry in page_items:
            item: dict[str, object] = {
                "Key": key,
                "Size": len(entry["Body"]),  # type: ignore[arg-type]
            }
            if not self.omit_last_modified:
                item["LastModified"] = entry["LastModified"]
            contents.append(item)

        resp: dict[str, object] = {
            "Contents": contents,
            "IsTruncated": is_truncated,
        }
        if is_truncated:
            resp["NextContinuationToken"] = str(next_idx)
        return resp

    def copy_object(self, **kwargs: object) -> dict[str, object]:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        copy_source = kwargs["CopySource"]
        assert isinstance(copy_source, dict)
        src_bucket = str(copy_source["Bucket"])
        src_key = str(copy_source["Key"])
        src_obj = self.objects.get((src_bucket, src_key))
        if src_obj is None:
            raise _client_error("NoSuchKey", 404)
        self.objects[(bucket, key)] = {
            "Body": bytes(src_obj["Body"]),  # type: ignore[arg-type]
            "ContentType": src_obj.get("ContentType"),
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
            "LastModified": datetime(2026, 12, 10, 13, 0, 0, tzinfo=timezone.utc),
        }
        return {"CopyObjectResult": {"ETag": '"copied"'}}


def _make_backend(kind: str, tmp_path: Path) -> StorageBackend:
    if kind == "local":
        return LocalStorageBackend(tmp_path / "storage")
    return S3StorageBackend(
        bucket_name="pipecraft-test-bucket",
        region="ap-south-1",
        prefix="test-env",
        client=_LifecycleFakeS3Client(),
    )


# ---------------------------------------------------------------------------
# 1. Prefix Validation & Workspace Isolation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_kind", ["local", "s3"])
@pytest.mark.parametrize(
    "bad_prefix",
    [
        "../escape",
        "workspaces/1/../../etc",
        "/etc/passwd",
        "/",
        "workspaces//1/",
        "workspaces\\1\\",
        "workspaces/./1/",
        "workspaces/1/\x00",
    ],
)
def test_invalid_prefixes_and_traversal_rejected(
    backend_kind: str,
    bad_prefix: str,
    tmp_path: Path,
) -> None:
    backend = _make_backend(backend_kind, tmp_path)
    with pytest.raises(ValueError):
        list(backend.iter_objects(bad_prefix))


@pytest.mark.parametrize("backend_kind", ["local", "s3"])
def test_valid_prefix_normalization_and_page_size_validation(
    backend_kind: str,
    tmp_path: Path,
) -> None:
    backend = _make_backend(backend_kind, tmp_path)
    assert StorageBackend.validate_storage_prefix("") == ""
    assert StorageBackend.validate_storage_prefix("workspaces/1/") == "workspaces/1/"
    assert StorageBackend.validate_storage_prefix("workspaces/1") == "workspaces/1"

    with pytest.raises(ValueError):
        list(backend.iter_objects("", page_size=0))


@pytest.mark.parametrize("backend_kind", ["local", "s3"])
def test_workspace_prefix_isolation_and_empty_or_missing_prefixes(
    backend_kind: str,
    tmp_path: Path,
) -> None:
    backend = _make_backend(backend_kind, tmp_path)
    keys = [
        "workspaces/1/projects/1/datasets/a.csv",
        "workspaces/1/projects/2/quarantine/run1/orders_rejected.csv",
        "workspaces/10/projects/1/datasets/b.csv",
        "lifecycle-quarantine/workspaces/1/projects/1/datasets/old.csv",
    ]
    for idx, key in enumerate(keys):
        backend.put_bytes(key, f"payload-{idx}".encode("utf-8"))

    # Trailing slash strictly isolates workspace 1 from workspace 10
    ws1_keys = [item.storage_key for item in backend.iter_objects("workspaces/1/")]
    assert ws1_keys == [
        "workspaces/1/projects/1/datasets/a.csv",
        "workspaces/1/projects/2/quarantine/run1/orders_rejected.csv",
    ]

    # Empty prefix lists everything under backend root/prefix
    all_keys = sorted(item.storage_key for item in backend.iter_objects(""))
    assert all_keys == sorted(keys)

    # Missing prefix returns empty iterator without error
    assert list(backend.iter_objects("workspaces/999/")) == []


# ---------------------------------------------------------------------------
# 2. Lazy / Bounded Pagination
# ---------------------------------------------------------------------------


def test_s3_iter_objects_is_lazy_and_bounded_by_page_size() -> None:
    fake_client = _LifecycleFakeS3Client()
    s3 = S3StorageBackend(
        bucket_name="pipecraft-bucket",
        region="us-east-1",
        prefix="prod",
        client=fake_client,
    )
    for idx in range(5):
        s3.put_bytes(f"workspaces/1/projects/1/datasets/f{idx}.csv", b"x")

    iterator = s3.iter_objects("workspaces/1/", page_size=2)
    assert len(fake_client.list_calls) == 0

    first = next(iterator)
    assert isinstance(first, StoredObjectSummary)
    assert len(fake_client.list_calls) == 1
    assert fake_client.list_calls[0]["MaxKeys"] == 2
    assert fake_client.list_calls[0]["Prefix"] == "prod/workspaces/1/"

    remaining = list(iterator)
    assert len(remaining) == 4
    assert len(fake_client.list_calls) == 3  # 2 + 2 + 1 across 3 pages


def test_local_iter_objects_is_lazy_generator(tmp_path: Path) -> None:
    local = LocalStorageBackend(tmp_path / "uploads")
    for idx in range(3):
        local.put_bytes(f"workspaces/1/projects/1/datasets/f{idx}.csv", b"data")

    it = local.iter_objects("workspaces/1/", page_size=1)
    first = next(it)
    assert first.storage_key == "workspaces/1/projects/1/datasets/f0.csv"
    rest = list(it)
    assert len(rest) == 2


# ---------------------------------------------------------------------------
# 3. Metadata Retrieval
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_kind", ["local", "s3"])
def test_get_metadata_consistent_across_local_and_s3(
    backend_kind: str,
    tmp_path: Path,
) -> None:
    backend = _make_backend(backend_kind, tmp_path)
    key = "workspaces/3/projects/7/datasets/sample.csv"
    backend.put_bytes(key, b"id,name\n1,alice\n")

    meta = backend.get_metadata(key)
    assert meta.storage_key == key
    assert meta.size_bytes == 16
    assert meta.is_directory is False
    assert meta.last_modified is not None
    assert meta.last_modified.tzinfo == timezone.utc

    with pytest.raises(StorageObjectNotFoundError):
        backend.get_metadata("workspaces/3/projects/7/datasets/missing.csv")


def test_s3_get_metadata_does_not_fabricate_missing_last_modified() -> None:
    fake_client = _LifecycleFakeS3Client(omit_last_modified=True)
    s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=fake_client)
    key = "workspaces/1/projects/1/datasets/no_mtime.csv"
    s3.put_bytes(key, b"abc")

    meta = s3.get_metadata(key)
    assert meta.size_bytes == 3
    assert meta.last_modified is None

    items = list(s3.iter_objects("workspaces/1/"))
    assert len(items) == 1
    assert items[0].last_modified is None


def test_s3_get_metadata_normalizes_non_utc_timezone() -> None:
    client = MagicMock()
    ist = timezone(timedelta(hours=5, minutes=30))
    client.head_object.return_value = {
        "ContentLength": 42,
        "LastModified": datetime(2026, 12, 10, 18, 0, 0, tzinfo=ist),
    }
    s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=client)
    meta = s3.get_metadata("workspaces/1/projects/1/datasets/tz.csv")
    assert meta.last_modified == datetime(2026, 12, 10, 12, 30, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 4. Object Copy, Overwrite Prevention, and Failure Safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend_kind", ["local", "s3"])
def test_copy_object_and_overwrite_prevention(
    backend_kind: str,
    tmp_path: Path,
) -> None:
    backend = _make_backend(backend_kind, tmp_path)
    src = "workspaces/2/projects/4/datasets/raw.csv"
    dst = f"lifecycle-quarantine/{src}"
    backend.put_bytes(src, b"col\nval\n")

    copied = backend.copy_object(src, dst)
    assert copied.storage_key == dst
    assert copied.size_bytes == 8
    assert backend.exists(src) is True
    assert backend.get_bytes(dst) == b"col\nval\n"

    # Default overwrite=False refuses to replace existing destination
    backend.put_bytes(src, b"updated\n")
    with pytest.raises(StorageConflictError):
        backend.copy_object(src, dst)
    assert backend.get_bytes(dst) == b"col\nval\n"

    # Explicit overwrite=True replaces destination
    overwritten = backend.copy_object(src, dst, overwrite=True)
    assert overwritten.size_bytes == 8
    assert backend.get_bytes(dst) == b"updated\n"

    # Self-copy and traversal rejected
    with pytest.raises(ValueError):
        backend.copy_object(src, src)
    with pytest.raises(ValueError):
        backend.copy_object("../bad.csv", dst)
    with pytest.raises(ValueError):
        backend.copy_object(src, "../bad.csv")


def test_local_copy_failure_preserves_source_and_cleans_temp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = LocalStorageBackend(tmp_path / "uploads")
    src = "workspaces/1/projects/1/datasets/src.csv"
    dst = "lifecycle-quarantine/workspaces/1/projects/1/datasets/src.csv"
    local.put_bytes(src, b"important-data")

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("backend.app.storage.local.shutil.copyfileobj", _boom)
    with pytest.raises(StorageError, match="Local storage copy failed"):
        local.copy_object(src, dst)

    assert local.get_bytes(src) == b"important-data"
    assert local.exists(dst) is False
    leftover_temps = list((tmp_path / "uploads").rglob(".pipecraft_copy_*"))
    assert leftover_temps == []


def test_s3_copy_failure_and_size_mismatch_preserve_source() -> None:
    client = MagicMock()
    s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=client)
    src = "workspaces/1/projects/1/datasets/src.csv"
    dst = "lifecycle-quarantine/workspaces/1/projects/1/datasets/src.csv"

    # 1. Transient failure during copy_object preserves source
    client.head_object.side_effect = [
        {"ContentLength": 100},  # src metadata
        _client_error("404", 404),  # dst exists check
    ]
    client.copy_object.side_effect = _client_error("ServiceUnavailable", 503)
    with pytest.raises(TransientStorageError):
        s3.copy_object(src, dst)
    client.delete_object.assert_not_called()

    # 2. Size mismatch after copy cleans up partial dst and raises StorageError
    client.reset_mock()
    client.copy_object.side_effect = None
    client.head_object.side_effect = [
        {"ContentLength": 100},  # src metadata
        _client_error("404", 404),  # dst exists check
        {"ContentLength": 64},  # dst verification mismatch
    ]
    with pytest.raises(StorageError, match="size mismatch"):
        s3.copy_object(src, dst)
    client.delete_object.assert_called_once_with(Bucket="b", Key=dst)


# ---------------------------------------------------------------------------
# 5. Permission & Transient Error Translation
# ---------------------------------------------------------------------------


def test_s3_permission_and_transient_errors_across_lifecycle_methods() -> None:
    client = MagicMock()
    s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=client)

    client.list_objects_v2.side_effect = _client_error("AccessDenied", 403)
    with pytest.raises(StoragePermissionError):
        list(s3.iter_objects("workspaces/1/"))

    client.list_objects_v2.side_effect = BotoCoreError()
    with pytest.raises(TransientStorageError):
        list(s3.iter_objects("workspaces/1/"))

    client.head_object.side_effect = _client_error("AccessDenied", 403)
    with pytest.raises(StoragePermissionError):
        s3.get_metadata("workspaces/1/projects/1/datasets/a.csv")

    client.head_object.side_effect = _client_error("SlowDown", 503)
    with pytest.raises(TransientStorageError):
        s3.get_metadata("workspaces/1/projects/1/datasets/a.csv")


def test_local_permission_error_translation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = LocalStorageBackend(tmp_path / "uploads")
    key = "workspaces/1/projects/1/datasets/a.csv"
    local.put_bytes(key, b"data")

    def _deny_stat(self: Path, *_args: object, **_kwargs: object) -> object:
        raise PermissionError("EACCES")

    monkeypatch.setattr(Path, "stat", _deny_stat)
    with pytest.raises(StoragePermissionError):
        local.get_metadata(key)


# ---------------------------------------------------------------------------
# 6. Configuration Isolation
# ---------------------------------------------------------------------------


def test_storage_settings_loads_without_jwt_secret_and_preserves_backend_auth_strictness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env.missing"
    monkeypatch.setenv("PLATFORM_PERSISTENCE", "postgres")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_BUCKET_NAME", "pipecraft-prod")
    monkeypatch.setenv("S3_REGION", "ap-south-1")
    monkeypatch.setenv("S3_KEY_PREFIX", "prod")

    storage_cfg = StorageSettings.from_env(env_file=env_file)
    assert storage_cfg.storage_backend == "s3"
    assert storage_cfg.s3_bucket_name == "pipecraft-prod"
    assert storage_cfg.s3_region == "ap-south-1"
    assert storage_cfg.s3_key_prefix == "prod"

    # API BackendSettings must still fail fast without JWT_SECRET_KEY
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        BackendSettings.from_env(env_file=env_file)


# ---------------------------------------------------------------------------
# 7. Independent Audit Adversarial Tests
# ---------------------------------------------------------------------------


def test_local_symlink_escape_attempts_blocked(tmp_path: Path) -> None:
    root = tmp_path / "uploads"
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("secret", encoding="utf-8")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "leak.csv").write_text("leak", encoding="utf-8")

    local = LocalStorageBackend(root)
    ws_dir = root / "workspaces" / "1" / "projects" / "1" / "datasets"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "escape_file.csv").symlink_to(outside)
    (root / "workspaces" / "2").symlink_to(outside_dir)

    # iter_objects must not yield symlinked files or descend into symlinked dirs
    listed = [item.storage_key for item in local.iter_objects("")]
    assert listed == []

    # Direct access via get_metadata and copy_object must reject symlink escapes
    with pytest.raises(ValueError, match="path traversal"):
        local.get_metadata("workspaces/1/projects/1/datasets/escape_file.csv")
    with pytest.raises(ValueError, match="path traversal"):
        local.copy_object(
            "workspaces/1/projects/1/datasets/escape_file.csv",
            "lifecycle-quarantine/workspaces/1/projects/1/datasets/escape_file.csv",
        )
    with pytest.raises(ValueError, match="path traversal"):
        list(local.iter_objects("workspaces/2/"))


def test_local_copy_overwrite_false_concurrent_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two concurrent copy_object(..., overwrite=False) calls must be atomic."""
    import os
    import threading
    from concurrent.futures import ThreadPoolExecutor

    local = LocalStorageBackend(tmp_path / "uploads")
    src1 = "workspaces/1/projects/1/datasets/src1.csv"
    src2 = "workspaces/1/projects/1/datasets/src2.csv"
    dst = "lifecycle-quarantine/workspaces/1/projects/1/datasets/shared.csv"
    local.put_bytes(src1, b"first-writer")
    local.put_bytes(src2, b"second-writer")

    barrier = threading.Barrier(2, timeout=2.0)
    orig_link = os.link

    def _synchronized_link(src: object, target: object) -> None:
        barrier.wait()
        orig_link(src, target)

    monkeypatch.setattr("backend.app.storage.local.os.link", _synchronized_link)

    def _run_copy(src_key: str) -> str:
        try:
            local.copy_object(src_key, dst, overwrite=False)
            return "ok"
        except StorageConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_run_copy, [src1, src2]))

    assert sorted(results) == ["conflict", "ok"]
    winner_bytes = local.get_bytes(dst)
    assert winner_bytes in {b"first-writer", b"second-writer"}
    assert local.get_bytes(src1) == b"first-writer"
    assert local.get_bytes(src2) == b"second-writer"
    assert list((tmp_path / "uploads").rglob(".pipecraft_copy_*")) == []


def test_local_copy_unsupported_hardlink_fails_safely_without_replacing_dest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno

    local = LocalStorageBackend(tmp_path / "uploads")
    src = "workspaces/1/projects/1/datasets/src.csv"
    dst = "lifecycle-quarantine/workspaces/1/projects/1/datasets/dst.csv"
    local.put_bytes(src, b"new-content")

    def _unsupported_link(_src: object, _dst: object) -> None:
        raise OSError(errno.EOPNOTSUPP, "hard links not supported")

    monkeypatch.setattr("backend.app.storage.local.os.link", _unsupported_link)

    with pytest.raises(StorageError, match="Atomic no-overwrite publication failed"):
        local.copy_object(src, dst, overwrite=False)

    assert local.exists(dst) is False
    assert local.get_bytes(src) == b"new-content"
    assert list((tmp_path / "uploads").rglob(".pipecraft_copy_*")) == []


def test_local_copy_existing_dest_preserves_contents_and_cleans_temp(
    tmp_path: Path,
) -> None:
    local = LocalStorageBackend(tmp_path / "uploads")
    src = "workspaces/1/projects/1/datasets/src.csv"
    dst = "lifecycle-quarantine/workspaces/1/projects/1/datasets/dst.csv"
    local.put_bytes(src, b"replacement-data")
    local.put_bytes(dst, b"original-quarantine")

    with pytest.raises(StorageConflictError):
        local.copy_object(src, dst, overwrite=False)

    assert local.get_bytes(dst) == b"original-quarantine"
    assert local.get_bytes(src) == b"replacement-data"
    assert list((tmp_path / "uploads").rglob(".pipecraft_copy_*")) == []

    # overwrite=True still replaces atomically and cleans up temp files
    meta = local.copy_object(src, dst, overwrite=True)
    assert meta.size_bytes == len(b"replacement-data")
    assert local.get_bytes(dst) == b"replacement-data"
    assert local.get_bytes(src) == b"replacement-data"
    assert list((tmp_path / "uploads").rglob(".pipecraft_copy_*")) == []


def test_s3_copy_rejects_objects_over_5gib_without_modifying_source_or_dest() -> None:
    client = MagicMock()
    s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=client)
    src = "workspaces/1/projects/1/datasets/huge.csv"
    dst = "lifecycle-quarantine/workspaces/1/projects/1/datasets/huge.csv"

    client.head_object.return_value = {"ContentLength": (5 * 1024 * 1024 * 1024) + 1}
    with pytest.raises(StorageError, match="5 GiB"):
        s3.copy_object(src, dst)

    client.copy_object.assert_not_called()
    client.delete_object.assert_not_called()
