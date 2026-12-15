# PipeCraft 2.0 — `STR-01`: `S3StorageBackend` & Worker Storage Decoupling

**Baseline:** `b6b7b89` (`feat(deploy): add nginx edge protection and operations runbook`)
**Status:** Implemented and unit-tested locally with mocked `boto3` (not yet committed; live AWS S3 provisioning remains pending).

---

## 1. Architecture Before & After

- **Before (`STR-01` Blocker):**
  - `S3StorageBackend` (`backend/app/storage/base.py`) raised `NotImplementedError` on every method; `get_storage_backend()` passed empty strings `bucket_name="", region=""`.
  - `backend/worker/runner.py` instantiated `LocalStorageBackend(config.local_storage_dir)` directly and called `storage._safe_path(...)`, coupling the worker to a single-host local filesystem.
- **After (`STR-01`):**
  - `StorageBackend` (`backend/app/storage/base.py`) defines a backend-independent contract (`put_bytes`, `get_bytes`, `download_to_path`, `exists`, `get_size`, `delete`, `validate_storage_key`) and typed error hierarchy (`StorageError`, `StorageObjectNotFoundError`, `StoragePermissionError`, `TransientStorageError`).
  - `S3StorageBackend` (`backend/app/storage/s3.py`) implements the contract via `boto3` using standard IAM/default credential chains (`AES256` SSE, bounded timeouts/retries, error translation).
  - `backend/worker/runner.py` uses `build_worker_storage(config)` and `tempfile.TemporaryDirectory(prefix=f"pipecraft_job_{job.job_id}_")` in `process_job()`, staging inputs via `storage.download_to_path(...)` and cleaning up on both success and failure.

---

## 2. Storage Interface & Object-Key Design

- **Workspace-Scoped Keys:**
  - Dataset uploads: `workspaces/<workspace_id>/projects/<project_id>/datasets/<uuid4>.csv`
  - Quarantine artifacts: `workspaces/<workspace_id>/projects/<project_id>/quarantine/<run_code>/<source_name>_rejected.csv`
- **Traversal Prevention:** `StorageBackend.validate_storage_key()` rejects empty keys, null bytes (`\x00`), backslashes (`\`), leading slashes, `//`, and `.` / `..` segments before any filesystem or S3 call.
- **No Absolute Paths:** Persistent metadata (`platform.datasets.storage_key`, `platform.etl_run_source_quality.quarantine_storage_key`) stores relative keys only.

---

## 3. Configuration (`Local` vs `S3`)

- **Local Development (`STORAGE_BACKEND=local`, default):** Uses `LOCAL_STORAGE_DIR` (`data/uploads`); requires zero AWS credentials or bucket configuration.
- **S3 Mode (`STORAGE_BACKEND=s3`):** Requires `S3_BUCKET_NAME` and `S3_REGION` (or `AWS_REGION`), with optional `S3_ENDPOINT_URL` (for S3-compatible endpoints) and `S3_KEY_PREFIX`. `BackendSettings.__post_init__()` fails fast with `ValueError` if required S3 settings are missing.
- **Dependency Added:** `boto3==1.44.22` in `requirements.txt` (standard AWS SDK for Python; zero hardcoded credentials).

---

## 4. Worker Temporary-File Lifecycle & Error Handling

- Each `process_job()` invocation creates an isolated `tempfile.TemporaryDirectory` (`pipecraft_job_<job_id>_*`) so concurrent workers cannot collide.
- `_resolve_job_inputs()` downloads mapped CSVs via `storage.download_to_path()`, streaming in 64 KB chunks (`shutil.copyfileobj`) and deleting partial target files if S3 transport fails mid-download.
- Missing objects (`StorageObjectNotFoundError`) raise `JobValidationError` -> `_fail_queued_job_with_run()`.
- Permission (`403` -> `StoragePermissionError`) and transient (`5xx`/`BotoCoreError` -> `TransientStorageError`) errors exit `process_job()` through the existing owned-attempt retry/requeue path while `TemporaryDirectory` cleans up automatically.
- Existing `(claim_token, claim_generation)` fencing, ETL transactions, and `UncertainCommitError` reconciliation remain unchanged.

---

## 5. Testing & Known Limitations

- **Executed Tests:**
  - `tests/test_s3_storage_and_worker.py` (6 tests), `tests/test_worker_and_jobs.py` (7 tests), `tests/test_worker_supervision.py` (8 tests): **21 passed, 1 warning in 5.21s**.
  - Full Python suite (`.venv/bin/pytest -q`): **126 passed, 1 warning in 9.85s**.
- **Limitations & Future AWS Provisioning:**
  - All S3 tests use a mocked `boto3` client; live IAM-role + private S3 bucket testing remains pending AWS provisioning.
  - Upload confirmation (`backend/app/routers/datasets.py`) still buffers confirmed CSVs in RAM up to `MAX_UPLOAD_SIZE_MB=10` for `inspect_csv_bytes()`.
  - `STR-02` (orphan upload/quarantine cleanup) and `DAT-02` (production migrations `04`/`05`) remain separate blockers.
