"""Tests for STR-01 S3StorageBackend, LocalStorageBackend, and worker storage decoupling."""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import BotoCoreError, ClientError

from backend.app.config import BackendSettings
from backend.app.dependencies import get_storage_backend
from backend.app.repositories.platform_repo import DatasetRecord, JobRecord
from backend.app.storage.base import (
    S3StorageBackend,
    StorageBackend,
    StorageObjectNotFoundError,
    StoragePermissionError,
    TransientStorageError,
)
from backend.app.storage.local import LocalStorageBackend
from backend.worker.runner import (
    WorkerConfig,
    _resolve_job_inputs,
    build_worker_storage,
    process_job,
)
from src.services.etl_service import ETLRunSummary, UncertainCommitError


def _client_error(code: str, status: int) -> ClientError:
    return ClientError(
        error_response={
            "Error": {"Code": code, "Message": f"Mock {code}"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        operation_name="S3Op",
    )


def _make_job(job_id: int = 1, workspace_id: int = 2, project_id: int = 3) -> JobRecord:
    now = datetime.now(timezone.utc)
    return JobRecord(
        job_id=job_id,
        workspace_id=workspace_id,
        project_id=project_id,
        run_id=None,
        execution_mode="incremental",
        status="queued",
        current_stage="queued",
        records_processed=0,
        records_accepted=0,
        records_rejected=0,
        error_message=None,
        attempt_count=0,
        max_attempts=3,
        worker_heartbeat_at=now,
        started_at=None,
        finished_at=None,
        created_at=now,
        claim_token=f"tok-{job_id}",
        claim_generation=1,
    )


def _make_dataset(
    dataset_id: int,
    dataset_type: str,
    storage_key: str,
    workspace_id: int = 2,
    project_id: int = 3,
) -> DatasetRecord:
    return DatasetRecord(
        dataset_id=dataset_id,
        workspace_id=workspace_id,
        project_id=project_id,
        dataset_type=dataset_type,
        original_filename=f"{dataset_type}.csv",
        storage_key=storage_key,
        file_size_bytes=12,
        row_count=1,
        status="mapped",
        detected_columns=[],
        duplicate_columns=[],
        sample_records=[],
        suggested_mapping={},
        column_mapping={"id": "id"},
        created_at=datetime.now(timezone.utc),
    )


class _FakeS3Client:
    """In-memory mock of boto3 S3 client."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, object]] = {}

    def put_object(self, **kwargs: object) -> dict[str, object]:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        body = bytes(kwargs["Body"])  # type: ignore[arg-type]
        self.objects[(bucket, key)] = {
            "Body": body,
            "ContentType": kwargs.get("ContentType"),
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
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
        return {"ContentLength": len(obj["Body"])}  # type: ignore[arg-type]

    def delete_object(self, **kwargs: object) -> dict[str, object]:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        self.objects.pop((bucket, key), None)
        return {}


# ---------------------------------------------------------------------------
# 1. LocalStorageBackend Tests
# ---------------------------------------------------------------------------


def test_local_storage_crud_download_and_traversal_protection(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path / "uploads")
    key = StorageBackend.build_dataset_storage_key(workspace_id=2, project_id=5)
    assert key.startswith("workspaces/2/projects/5/datasets/")

    info = storage.put_bytes(key, b"a,b\n1,2\n")
    assert info.size_bytes == 8
    assert storage.exists(key) is True
    assert storage.get_size(key) == 8
    assert storage.get_bytes(key) == b"a,b\n1,2\n"

    staged = storage.download_to_path(key, tmp_path / "stage" / "data.csv")
    assert staged.read_bytes() == b"a,b\n1,2\n"

    storage.delete(key)
    assert storage.exists(key) is False
    with pytest.raises(StorageObjectNotFoundError):
        storage.get_bytes(key)

    for bad_key in ("../escape.csv", "workspaces/1/../../etc/passwd", "bad\\key.csv", ""):
        with pytest.raises(ValueError):
            storage.put_bytes(bad_key, b"x")


# ---------------------------------------------------------------------------
# 2. S3StorageBackend & Configuration Tests (Mocked boto3; Zero AWS Calls)
# ---------------------------------------------------------------------------


def test_s3_storage_crud_encryption_and_prefix_isolation(tmp_path: Path) -> None:
    fake_client = _FakeS3Client()
    s3 = S3StorageBackend(
        bucket_name="pipecraft-private",
        region="ap-south-1",
        prefix="prod-env",
        client=fake_client,
    )
    key = StorageBackend.build_dataset_storage_key(workspace_id=10, project_id=20)
    info = s3.put_bytes(key, b"id,val\n1,ok\n")
    assert info.size_bytes == 12

    raw_entry = fake_client.objects[("pipecraft-private", f"prod-env/{key}")]
    assert raw_entry["ServerSideEncryption"] == "AES256"
    assert raw_entry["ContentType"] == "text/csv"

    assert s3.exists(key) is True
    assert s3.get_size(key) == 12
    assert s3.get_bytes(key) == b"id,val\n1,ok\n"

    staged = s3.download_to_path(key, tmp_path / "s3_stage" / "customers.csv")
    assert staged.read_bytes() == b"id,val\n1,ok\n"

    s3.delete(key)
    assert s3.exists(key) is False
    # Deleting non-existent key is idempotent
    s3.delete(key)

    with pytest.raises(ValueError):
        s3.get_bytes("../traversal.csv")


def test_s3_storage_error_translation(tmp_path: Path) -> None:
    client = MagicMock()
    s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=client)

    # Missing object -> StorageObjectNotFoundError / exists=False
    client.head_object.side_effect = _client_error("NoSuchKey", 404)
    client.get_object.side_effect = _client_error("NoSuchKey", 404)
    assert s3.exists("workspaces/1/projects/1/datasets/missing.csv") is False
    with pytest.raises(StorageObjectNotFoundError):
        s3.get_bytes("workspaces/1/projects/1/datasets/missing.csv")
    with pytest.raises(StorageObjectNotFoundError):
        s3.get_size("workspaces/1/projects/1/datasets/missing.csv")

    # Permission failure -> StoragePermissionError
    client.get_object.side_effect = _client_error("AccessDenied", 403)
    with pytest.raises(StoragePermissionError):
        s3.get_bytes("workspaces/1/projects/1/datasets/secret.csv")

    # Transient 503 / BotoCoreError -> TransientStorageError
    client.put_object.side_effect = _client_error("SlowDown", 503)
    with pytest.raises(TransientStorageError):
        s3.put_bytes("workspaces/1/projects/1/datasets/a.csv", b"x")

    client.get_object.side_effect = BotoCoreError()
    target = tmp_path / "partial.csv"
    with pytest.raises(TransientStorageError):
        s3.download_to_path("workspaces/1/projects/1/datasets/a.csv", target)
    assert not target.exists()


def test_storage_config_validation_and_factory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty_env = tmp_path / ".env.empty"
    empty_env.write_text("", encoding="utf-8")

    # Local mode works without AWS credentials or bucket config
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("S3_BUCKET_NAME", raising=False)
    monkeypatch.delenv("S3_REGION", raising=False)
    local_cfg = BackendSettings.from_env(env_file=empty_env)
    assert isinstance(get_storage_backend(local_cfg), LocalStorageBackend)

    # S3 mode fails fast when bucket or region missing
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    with pytest.raises(ValueError, match="S3_BUCKET_NAME"):
        BackendSettings.from_env(env_file=empty_env)

    monkeypatch.setenv("S3_BUCKET_NAME", "my-bucket")
    with pytest.raises(ValueError, match="S3_REGION"):
        BackendSettings.from_env(env_file=empty_env)

    monkeypatch.setenv("S3_REGION", "ap-south-1")
    s3_cfg = BackendSettings.from_env(env_file=empty_env)
    backend = get_storage_backend(s3_cfg)
    assert isinstance(backend, S3StorageBackend)
    assert backend.bucket_name == "my-bucket"
    assert backend.region == "ap-south-1"


# ---------------------------------------------------------------------------
# 3. Worker Storage Decoupling, Temp Cleanup & Concurrency Tests
# ---------------------------------------------------------------------------


def test_worker_stages_s3_inputs_to_temp_dir_and_cleans_up_on_success_and_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeS3Client()
    s3 = S3StorageBackend(bucket_name="pipecraft-bucket", region="us-east-1", client=fake_client)
    c_key = StorageBackend.build_dataset_storage_key(2, 3)
    o_key = StorageBackend.build_dataset_storage_key(2, 3)
    s3.put_bytes(c_key, b"customer_id,email\nC1,a@b.com\n")
    s3.put_bytes(o_key, b"order_id,customer_id\nO1,C1\n")

    ds_map = {
        "customers": _make_dataset(1, "customers", c_key),
        "orders": _make_dataset(2, "orders", o_key),
    }
    monkeypatch.setattr(
        "backend.worker.runner._resolve_job_inputs",
        lambda _e, _j, storage, work_dir: (
            None,
            None,
            storage.download_to_path(ds_map["customers"].storage_key, work_dir / "customers.csv"),
            ds_map["customers"].column_mapping,
            storage.download_to_path(ds_map["orders"].storage_key, work_dir / "orders.csv"),
            ds_map["orders"].column_mapping,
        ),
    )

    seen_dirs: list[Path] = []

    def _fake_etl(req) -> ETLRunSummary:
        assert req.customers_csv_path.is_file()
        assert req.orders_csv_path.is_file()
        assert req.quarantine_storage is s3
        seen_dirs.append(req.customers_csv_path.parent)
        return ETLRunSummary(
            run_id=10,
            run_code="run_10",
            workspace_id=2,
            project_id=3,
            mode="incremental",
            status="success",
            extracted_counts={},
            valid_counts={},
            rejected_counts={},
            staging_counts={},
            warehouse_counts={},
            quarantine_paths={},
            watermarks={},
        )

    monkeypatch.setattr("backend.worker.runner.execute_etl_batch", _fake_etl)
    cfg = WorkerConfig(storage_backend="s3", s3_bucket_name="pipecraft-bucket", s3_region="us-east-1")
    job = _make_job(job_id=7)

    # Success path cleans up TemporaryDirectory
    summary = process_job(MagicMock(), job, cfg, storage=s3)
    assert summary is not None
    assert len(seen_dirs) == 1
    assert not seen_dirs[0].exists()

    # Failure path (UncertainCommitError & generic error) also cleans up TemporaryDirectory
    monkeypatch.setattr(
        "backend.worker.runner.execute_etl_batch",
        MagicMock(
            side_effect=UncertainCommitError(
                run_id=11, workspace_id=2, project_id=3, cause=RuntimeError("lost")
            )
        ),
    )
    assert process_job(MagicMock(), job, cfg, storage=s3) is None
    assert not any(d.exists() for d in seen_dirs)


def test_worker_missing_s3_object_and_concurrent_temp_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_client = _FakeS3Client()
    s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=fake_client)

    # Missing S3 object -> JobValidationError -> _fail_queued_job_with_run
    engine = MagicMock()
    row_c = SimpleRow("customers", "workspaces/2/projects/3/datasets/missing.csv")
    row_o = SimpleRow("orders", "workspaces/2/projects/3/datasets/missing_o.csv")
    monkeypatch.setattr("backend.worker.runner._row_to_dataset", lambda r: r)
    conn = MagicMock()
    conn.execute.return_value.all.return_value = [row_c, row_o]
    engine.connect.return_value.__enter__.return_value = conn

    failed_calls: list[str] = []
    monkeypatch.setattr(
        "backend.worker.runner._fail_queued_job_with_run",
        lambda _e, _j, msg: failed_calls.append(msg) or True,
    )
    assert process_job(engine, _make_job(job_id=8), WorkerConfig(), storage=s3) is None
    assert len(failed_calls) == 1
    assert "missing from storage" in failed_calls[0]

    # Concurrent workers with LocalStorageBackend use disjoint temp directories
    local = LocalStorageBackend(tmp_path / "local_store")
    k1 = StorageBackend.build_dataset_storage_key(1, 1)
    k2 = StorageBackend.build_dataset_storage_key(1, 2)
    local.put_bytes(k1, b"id\n1\n")
    local.put_bytes(k2, b"id\n2\n")

    assert isinstance(build_worker_storage(WorkerConfig(local_storage_dir=tmp_path)), LocalStorageBackend)

    staged_dirs: list[Path] = []
    monkeypatch.setattr(
        "backend.worker.runner._resolve_job_inputs",
        lambda _e, j, st, wd: (
            None,
            None,
            st.download_to_path(k1 if j.job_id == 1 else k2, wd / "customers.csv"),
            {},
            st.download_to_path(k1 if j.job_id == 1 else k2, wd / "orders.csv"),
            {},
        ),
    )

    def _capture_dir(req) -> ETLRunSummary:
        staged_dirs.append(req.customers_csv_path.parent)
        return ETLRunSummary(
            run_id=req.job_id or 1,
            run_code="r",
            workspace_id=req.workspace_id,
            project_id=req.project_id,
            mode="incremental",
            status="success",
            extracted_counts={},
            valid_counts={},
            rejected_counts={},
            staging_counts={},
            warehouse_counts={},
            quarantine_paths={},
            watermarks={},
        )

    monkeypatch.setattr("backend.worker.runner.execute_etl_batch", _capture_dir)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(
            pool.map(
                lambda jid: process_job(
                    MagicMock(), _make_job(job_id=jid), WorkerConfig(), storage=local
                ),
                [1, 2],
            )
        )
    assert len(staged_dirs) == 2
    assert staged_dirs[0] != staged_dirs[1]
    assert not staged_dirs[0].exists()
    assert not staged_dirs[1].exists()


def SimpleRow(dataset_type: str, storage_key: str) -> DatasetRecord:
    return _make_dataset(1 if dataset_type == "customers" else 2, dataset_type, storage_key)


def test_get_storage_backend_caches_s3_client_and_isolates_config_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from backend.app.dependencies import _singleton_s3_storage

    _singleton_s3_storage.cache_clear()
    boto_calls: list[tuple[str, str]] = []

    def _fake_boto_client(service: str, **kwargs: object) -> MagicMock:
        assert service == "s3"
        boto_calls.append((str(kwargs["region_name"]), str(kwargs.get("endpoint_url"))))
        return MagicMock()

    monkeypatch.setattr("backend.app.storage.s3.boto3.client", _fake_boto_client)

    cfg1 = BackendSettings(
        jwt_secret_key="a" * 32,
        jwt_algorithm="HS256",
        jwt_expire_minutes=60,
        cors_origins=("http://localhost:5173",),
        storage_backend="s3",
        local_storage_dir=tmp_path,
        max_upload_size_bytes=1024,
        platform_persistence="memory",
        s3_bucket_name="bucket-a",
        s3_region="us-east-1",
    )
    cfg2 = BackendSettings(
        jwt_secret_key="a" * 32,
        jwt_algorithm="HS256",
        jwt_expire_minutes=60,
        cors_origins=("http://localhost:5173",),
        storage_backend="s3",
        local_storage_dir=tmp_path,
        max_upload_size_bytes=1024,
        platform_persistence="memory",
        s3_bucket_name="bucket-b",
        s3_region="us-east-1",
    )

    s1_first = get_storage_backend(cfg1)
    s1_second = get_storage_backend(cfg1)
    s2 = get_storage_backend(cfg2)

    assert s1_first is s1_second
    assert s2 is not s1_first
    assert len(boto_calls) == 2
    _singleton_s3_storage.cache_clear()


def test_worker_real_resolve_and_transient_vs_permanent_storage_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Real _resolve_job_inputs + S3StorageBackend + TemporaryDirectory cleanup
    fake_client = _FakeS3Client()
    s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=fake_client)
    c_key = StorageBackend.build_dataset_storage_key(2, 3)
    o_key = StorageBackend.build_dataset_storage_key(2, 3)
    s3.put_bytes(c_key, b"customer_id,email\nC1,a@b.com\n")
    s3.put_bytes(o_key, b"order_id,customer_id\nO1,C1\n")

    engine = MagicMock()
    monkeypatch.setattr("backend.worker.runner._row_to_dataset", lambda r: r)
    conn = MagicMock()
    conn.execute.return_value.all.return_value = [
        _make_dataset(1, "customers", c_key),
        _make_dataset(2, "orders", o_key),
    ]
    engine.connect.return_value.__enter__.return_value = conn

    seen_dirs: list[Path] = []

    def _ok_etl(req) -> ETLRunSummary:
        seen_dirs.append(req.customers_csv_path.parent)
        assert req.customers_csv_path.read_bytes() == b"customer_id,email\nC1,a@b.com\n"
        assert req.orders_csv_path.read_bytes() == b"order_id,customer_id\nO1,C1\n"
        return ETLRunSummary(
            run_id=50,
            run_code="run_50",
            workspace_id=2,
            project_id=3,
            mode="incremental",
            status="success",
            extracted_counts={},
            valid_counts={},
            rejected_counts={},
            staging_counts={},
            warehouse_counts={},
            quarantine_paths={},
            watermarks={},
        )

    monkeypatch.setattr("backend.worker.runner.execute_etl_batch", _ok_etl)
    res = process_job(engine, _make_job(job_id=50), WorkerConfig(), storage=s3)
    assert res is not None
    assert len(seen_dirs) == 1
    assert not seen_dirs[0].exists()

    # 2. TransientStorageError during staging requeues safely without failing job
    err_client = MagicMock()
    err_client.get_object.side_effect = _client_error("SlowDown", 503)
    err_s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=err_client)
    requeued: list[str] = []
    failed: list[str] = []
    monkeypatch.setattr(
        "backend.worker.runner._requeue_job",
        lambda _e, _j, msg: requeued.append(msg) or True,
    )
    monkeypatch.setattr(
        "backend.worker.runner._fail_queued_job_with_run",
        lambda _e, _j, msg: failed.append(msg) or True,
    )
    assert process_job(engine, _make_job(job_id=51), WorkerConfig(), storage=err_s3) is None
    assert len(requeued) == 1
    assert "Transient storage error" in requeued[0]
    assert failed == []

    # 3. Permanent StoragePermissionError is NOT retried as transient -> fails queued job cleanly
    perm_client = MagicMock()
    perm_client.get_object.side_effect = _client_error("AccessDenied", 403)
    perm_s3 = S3StorageBackend(bucket_name="b", region="us-east-1", client=perm_client)
    requeued.clear()
    failed.clear()
    assert process_job(engine, _make_job(job_id=52), WorkerConfig(), storage=perm_s3) is None
    assert requeued == []
    assert len(failed) == 1
    assert "Storage access failed" in failed[0]

    # 4. TransientStorageError during execute_etl_batch respects owned attempts & fencing
    monkeypatch.setattr(
        "backend.worker.runner.execute_etl_batch",
        MagicMock(side_effect=TransientStorageError("quarantine upload 503")),
    )
    monkeypatch.setattr("backend.worker.runner._read_owned_attempts", lambda _e, _j: (1, 3))
    requeued.clear()
    assert process_job(engine, _make_job(job_id=53), WorkerConfig(), storage=s3) is None
    assert len(requeued) == 1
    assert "Attempt 1 failed" in requeued[0]

    # Lost claim ownership leaves newer claim untouched
    monkeypatch.setattr("backend.worker.runner._read_owned_attempts", lambda _e, _j: None)
    requeued.clear()
    assert process_job(engine, _make_job(job_id=54), WorkerConfig(), storage=s3) is None
    assert requeued == []
