# PipeCraft 2.0 — `STR-01` Independent S3 Storage & Worker Decoupling Audit

**Phase:** `STR-01` — `S3StorageBackend` & Worker Storage Decoupling
**Audit Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `b6b7b89` (`feat(deploy): add nginx edge protection and operations runbook`)
**Audit Type:** Read-Only Independent Security & Architecture Audit
**Final Decision:** **APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

---

## 1. Executive Summary

`STR-01` replaces the `S3StorageBackend` stub with a `boto3`-based implementation (`backend/app/storage/s3.py`), adds key-traversal validation and `download_to_path()` to `StorageBackend` (`backend/app/storage/base.py`), and refactors `backend/worker/runner.py` to stage inputs into per-job `tempfile.TemporaryDirectory` instances instead of calling `LocalStorageBackend._safe_path()`.

- **Zero P0 or P1 defects** were identified.
- **Original audit** identified two P2 (Medium) and one P3 (Low) findings.
- **Closure remediation:** Both P2 findings (`STR01-01` and `STR01-02`) have been resolved and verified, leaving **0 P0, 0 P1, 0 open P2, and 1 open P3** (`STR01-03` live AWS S3/IAM validation).
- Independent execution confirms **23 passed** (`tests/test_s3_storage_and_worker.py` + `test_worker_and_jobs.py` + `test_worker_supervision.py`) and **128 passed** across the full Python suite.

---

## 2. Scope and Baseline

- **Branch / HEAD:** `main` at `b6b7b89`.
- **`STR-01` Files:**
  - Modified: `backend/app/storage/base.py`, `backend/app/storage/local.py`, `backend/app/config.py`, `backend/app/dependencies.py`, `backend/worker/runner.py`, `.env.example`, `requirements.txt`
  - Created: `backend/app/storage/s3.py`, `tests/test_s3_storage_and_worker.py`, `docs/STR01_S3_STORAGE_AND_WORKER_DECOUPLING.md`
- **Preserved Files:** `frontend/tsconfig.tsbuildinfo` and pre-existing untracked docs (`PHASE2B_*`, `PHASE4A_*`, `PHASE4E_*`, `PHASE4G_*`, `PIPECRAFT_PRODUCTION_READINESS_ASSESSMENT.md`) remain untouched.

---

## 3. Storage Interface Findings

Inspected `backend/app/storage/base.py:1-90`, `local.py:1-66`, `s3.py:1-162`:
- `LocalStorageBackend` and `S3StorageBackend` implement identical signatures and return semantics (`put_bytes`, `get_bytes`, `download_to_path`, `exists`, `get_size`, `delete`).
- `StorageBackend.validate_storage_key()` (`base.py:39-50`) is invoked before every operation in both backends.
- Missing objects raise `StorageObjectNotFoundError` (subclassing `FileNotFoundError`), `exists()` returns `False`, and `delete()` is idempotent.
- `put_bytes()` sets `ContentType="text/csv"` for `.csv` keys and `"application/octet-stream"` otherwise (`s3.py:97`) — it does **not** hardcode `text/csv` for non-CSV objects.

---

## 4. `S3StorageBackend` Implementation Findings

- Uses `boto3.client("s3", ...)` (`s3.py:55-68`) with `BotoConfig(connect_timeout=5, read_timeout=30, retries={"max_attempts": 3, "mode": "standard"})` and standard IAM/default credential chains.
- Sets `ServerSideEncryption="AES256"` on `put_object` (`s3.py:104`).
- `_translate_error()` (`s3.py:75-92`) distinguishes `404`/`NoSuchKey` (`StorageObjectNotFoundError`), `403`/`AccessDenied` (`StoragePermissionError`), `5xx`/`SlowDown`/`429`/`BotoCoreError` (`TransientStorageError`), and permanent `ClientError` (`StorageError`).
- `download_to_path()` (`s3.py:121-137`) streams in 64 KB chunks (`shutil.copyfileobj`), closes the S3 body stream in `finally`, and unlinks partial `target_path` on error.

---

## 5. Security Findings

- Zero hardcoded credentials; local mode requires no AWS configuration.
- `validate_storage_key()` rejects empty strings, `\x00`, `\`, leading `/`, `//`, and `..` traversal.
- Workspace isolation is enforced by `StorageBackend.build_dataset_storage_key()` / `build_quarantine_storage_key()` and router/worker project scoping (`require_project_access`, `job.workspace_id/project_id`).
- No object contents or AWS credentials are logged.

---

## 6. Worker Decoupling Findings

- `grep -rn "_safe_path" backend/ src/` confirms zero `_safe_path` calls outside `backend/app/storage/local.py`.
- `process_job()` (`backend/worker/runner.py:540-668`) creates `tempfile.TemporaryDirectory(prefix=f"pipecraft_job_{job.job_id}_")` per execution, stages CSVs via `storage.download_to_path()`, and cleans up on both success and failure.
- Missing objects (`StorageObjectNotFoundError`) raise `JobValidationError` -> `_fail_queued_job_with_run()`.
- Claim-token/generation fencing, ETL transactions, and `UncertainCommitError` reconciliation remain untouched.

---

## 7. Configuration Findings

- `STORAGE_BACKEND=local` remains the default in `backend/app/config.py` and `.env.example`; `.env` was not modified.
- `STORAGE_BACKEND=s3` validates `S3_BUCKET_NAME` and `S3_REGION` (or `AWS_REGION`) at config load time (`config.py`).
- `boto3==1.44.22` is pinned cleanly in `requirements.txt` with zero dependency conflicts.

---

## 8. Test-Quality Findings

Inspected `tests/test_s3_storage_and_worker.py` (6 tests):
- Verifies `LocalStorageBackend` CRUD, `download_to_path`, and traversal rejection.
- Verifies `S3StorageBackend` upload (`AES256`, `text/csv`), download, `exists`, `get_size`, idempotent `delete`, prefix isolation, `404`/`403`/`503`/`BotoCoreError` translation, and partial download cleanup using mocked `boto3` (zero live AWS calls).
- Verifies `TemporaryDirectory` cleanup on success and `UncertainCommitError`, missing S3 object `JobValidationError` handling, and concurrent disjoint temp directories.
- Minor gap noted in `STR01-02`.

---

## 9. Regression Assessment

- `.venv/bin/pytest tests/test_s3_storage_and_worker.py tests/test_worker_and_jobs.py tests/test_worker_supervision.py -v`: **23 passed, 1 warning in 5.49s**.
- `.venv/bin/pytest -q`: **128 passed, 1 warning in 11.57s**.
- `git diff --check`: Exited `0`.

---

## 10. Findings by Severity (P0–P3)

### `STR01-01` — Per-Request `boto3.client` Creation in `get_storage_backend()` **(RESOLVED)**
- **Severity:** **P2 (Medium)** -> **Resolved**
- **Location:** `backend/app/dependencies.py:37-69`
- **Original Finding:** `get_storage_backend()` instantiated a new `S3StorageBackend` (`boto3.client("s3")`) on every FastAPI request in `s3` mode.
- **Resolution & Evidence:** Added `@lru_cache(maxsize=4)` helper `_singleton_s3_storage(bucket_name, region, endpoint_url, prefix)` so identical configs reuse the same `S3StorageBackend` and `boto3` client while config changes receive a distinct instance. Verified by `test_get_storage_backend_caches_s3_client_and_isolates_config_changes`.

### `STR01-02` — Mocked `_resolve_job_inputs` & Missing `TransientStorageError` Worker Handling/Tests **(RESOLVED)**
- **Severity:** **P2 (Medium)** -> **Resolved**
- **Location:** `backend/worker/runner.py:559-595`, `tests/test_s3_storage_and_worker.py`
- **Original Finding:** One S3 worker test monkeypatched `_resolve_job_inputs`, and `TransientStorageError` during `_resolve_job_inputs()` was unhandled in `process_job()`.
- **Resolution & Evidence:** Updated `process_job()` to catch `TransientStorageError` (requeueing via `_requeue_job`) and permanent `StorageError` (failing cleanly via `_fail_queued_job_with_run`) while cleaning up `TemporaryDirectory`. Verified by `test_worker_real_resolve_and_transient_vs_permanent_storage_errors`.

### `STR01-03` — Live AWS S3 & IAM Role Verification Pending
- **Severity:** **P3 (Low)**
- **Location:** `backend/app/storage/s3.py`
- **Evidence:** All S3 tests run against `_FakeS3Client` / `MagicMock` (zero live AWS calls).
- **Required External Validation:** Provision private S3 bucket + least-privilege IAM policy/role, then verify upload/download, workspace prefix isolation, failure handling, and credential rotation/expiry behavior.

---

## 11. Required Remediations

None required prior to committing `STR-01`. All P0/P1 storage-contract, security, and worker-decoupling requirements are satisfied.

---

## 12. Final Recommendation

**APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

`STR-01` is ready for commit. Production `pipecraft` DB (`8` runs), `.env`, and AWS resources remain completely untouched.
