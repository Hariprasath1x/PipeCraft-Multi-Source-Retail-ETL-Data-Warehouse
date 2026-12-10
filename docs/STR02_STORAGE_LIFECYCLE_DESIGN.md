# PipeCraft 2.0 — `STR-02`: Storage Lifecycle Management & Orphan Artifact Cleanup Design

**Phase:** `STR-02` (Phase 0 — Architecture Inspection & Design)
**Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `c514582f09d54c6e2460a982fa0e5e7f2e57aad6` (`feat(storage): add S3 backend and decouple ETL worker`)
**Status:** **Design Proposal Only — Awaiting Review & Approval (No Code/DB/Storage Changes Made)**

---

## 1. Existing Architecture & File References

- **Storage Abstraction (`backend/app/storage/`):**
  - `base.py`: `StorageBackend` (`put_bytes`, `get_bytes`, `download_to_path`, `exists`, `get_size`, `delete`, `validate_storage_key`, `build_dataset_storage_key`, `build_quarantine_storage_key`) and typed exceptions (`StorageError`, `StorageObjectNotFoundError`, `StoragePermissionError`, `TransientStorageError`).
  - `local.py`: `LocalStorageBackend` (`data/uploads` default).
  - `s3.py`: `S3StorageBackend` (`boto3==1.44.22`, `AES256` SSE, standard IAM credentials).
  - `backend/app/dependencies.py`: `get_storage_backend()` with `@lru_cache(maxsize=4)` `_singleton_s3_storage`.
- **Worker & ETL Pipeline:**
  - `backend/worker/runner.py`: `process_job()` creates `tempfile.TemporaryDirectory(prefix=f"pipecraft_job_{job.job_id}_")` in OS temp space, stages mapped datasets via `_resolve_job_inputs()`, and passes `quarantine_storage` to `execute_etl_batch()`.
  - `src/load/quality_loader.py:68-94`: `upload_quarantine_artifacts()` uploads `<ws>/<proj>/quarantine/<run_code>/<source>_rejected.csv` *before* TX 2 commits `platform.etl_run_source_quality`.
  - `src/main.py`: CLI entry point (`python -m src.main run --mode ...`) using `argparse` subcommands.
- **Database Tables (`backend/app/repositories/sqlalchemy_platform_repo.py`, `src/load/quality_loader.py`):**
  - `platform.projects` (includes soft-delete `deleted_at`)
  - `platform.pending_uploads` (`upload_token`, `storage_key`, `uploaded_size_bytes` [`NULL`, `-1` reserved, `>= 0`], `expires_at`)
  - `platform.datasets` (`dataset_id`, `workspace_id`, `project_id`, `storage_key`, `status`, `created_at`)
  - `platform.etl_jobs` (`job_id`, `workspace_id`, `project_id`, `run_id`, `status`, `attempt_count`, `max_attempts`, `claim_token`, `claim_generation`, `finished_at`)
  - `platform.project_execution_locks` (`project_id`, `expires_at`)
  - `metadata.etl_pipeline_runs` (`run_id`, `workspace_id`, `project_id`, `run_code`, `status`, `finished_at`)
  - `platform.etl_run_source_quality` (`quality_id`, `workspace_id`, `project_id`, `run_id`, `job_id`, `quarantine_storage_key`)

---

## 2. Current Storage Interface Capabilities & Gaps

`StorageBackend` currently supports single-key CRUD (`put_bytes`, `get_bytes`, `download_to_path`, `exists`, `get_size`, `delete`). It **lacks**:
1. **Bounded Prefix Listing:** Iterating objects under `workspaces/` or `lifecycle-quarantine/` without loading an entire bucket/tree into memory.
2. **Object Metadata Inspection:** Reading `size_bytes` and `last_modified` (`datetime`, UTC) without downloading object bytes.
3. **Safe Server-Side Copy / Move:** Copying an object to `lifecycle-quarantine/` without overwriting an existing destination, verifying destination existence/size before deleting source.

### Proposed Minimal Extension to `StorageBackend`
- `StoredObjectSummary(storage_key: str, size_bytes: int, last_modified: datetime)`
- `iter_objects(prefix: str = "", *, page_size: int = 100) -> Iterator[StoredObjectSummary]`
- `get_metadata(storage_key: str) -> StoredObjectSummary`
- `copy_object(source_key: str, dest_key: str, *, overwrite: bool = False) -> StoredObjectInfo`

No backend-specific logic is exposed to the worker; `LocalStorageBackend` implements these via `Path.rglob`/`stat`/`shutil.copyfile` and `S3StorageBackend` via `get_paginator("list_objects_v2")`, `head_object`, and `copy_object`.

---

## 3. Artifact Lifecycle & Ownership Model

All managed objects in `StorageBackend` use workspace/project-scoped keys:
- **Dataset CSV:** `workspaces/<ws_id>/projects/<proj_id>/datasets/<uuid>.csv`
- **ETL Quarantine CSV:** `workspaces/<ws_id>/projects/<proj_id>/quarantine/<run_code>/<source_name>_rejected.csv`
- **Lifecycle Quarantine (Staged Deletion):**
  - Payload: `lifecycle-quarantine/<original_key>`
  - Sidecar manifest: `lifecycle-quarantine/<original_key>.lifecycle.json` (contains `original_key`, `workspace_id`, `project_id`, `classification`, `reason`, `quarantined_at`, `eligible_for_purge_at`, `cleanup_run_id`, `size_bytes`).
- **OS Temp Worker Staging:** `<tempfile.gettempdir()>/pipecraft_job_<job_id>_*` (local host only, outside `StorageBackend`).

---

## 4. Definition of an Orphan Artifact (10-State Classification)

| # | Storage / DB State | Classification | Action |
|---|---|---|---|
| 1 | Dataset or quarantine key referenced by a **completed** job/run (project active) | `ACTIVE_REFERENCED` / `COMPLETED_ARTIFACT` | Retain (unless past explicit completed-artifact retention & not latest active dataset) |
| 2 | Quarantine/dataset key referenced by a **failed** job/run | `FAILED_JOB_ARTIFACT` | Retain for failed-job retention window (for debugging/audit) |
| 3 | Key belongs to a project with a **queued** job | `PROTECTED_ACTIVE_JOB` | **Never touch** |
| 4 | Key belongs to a project with a **running** (`validating`/`extracting`/`transforming`/`loading`) job or active `project_execution_locks` | `PROTECTED_ACTIVE_JOB` | **Never touch** |
| 5 | Key belongs to a **recoverable/retryable** job (`attempt_count < max_attempts`, non-terminal) | `PROTECTED_RETRYABLE_JOB` | **Never touch** |
| 6 | Key under `workspaces/<ws>/<proj>/...` with **no** matching `pending_uploads`, `datasets`, or `etl_run_source_quality` row | `ORPHAN_UNREFERENCED` | Eligible for **Quarantine** after grace period (e.g. failed TX 2 or aborted upload) |
| 7 | Key belonging to a **soft-deleted project** (`projects.deleted_at IS NOT NULL`) or missing/deleted run with no active/retryable jobs | `DELETED_PROJECT_OR_RUN_ARTIFACT` | Eligible for **Quarantine** after project/artifact retention window |
| 8 | Key in `pending_uploads` past `expires_at` (`uploaded_size_bytes` is `NULL`, `>= 0`, or `-1` abandoned past safety threshold) | `ABANDONED_UPLOAD` | Eligible for **Quarantine** (+ delete expired `pending_uploads` row) |
| 9 | OS temp dir `pipecraft_job_<job_id>_*` whose `job_id` is terminal or missing and no active process/heartbeat exists | `ABANDONED_TEMP_ARTIFACT` | Eligible for local temp cleanup after grace period |
| 10 | Object key outside `workspaces/<int>/projects/<int>/...` or unparseable/ambiguous ownership | `UNKNOWN_OWNERSHIP` | **Skip & report** (never quarantine or delete) |

---

## 5. Proposed Retention Policy (Configurable, Safe Defaults)

- `CLEANUP_INCOMPLETE_UPLOAD_GRACE_HOURS = 1` (after `pending_uploads.expires_at`; `24h` for `-1` in-progress reservations)
- `CLEANUP_UNREFERENCED_GRACE_HOURS = 24` (grace period before quarantining unreferenced objects)
- `CLEANUP_TEMP_DIR_GRACE_HOURS = 6` (for abandoned `pipecraft_job_*` OS temp dirs)
- `CLEANUP_FAILED_ARTIFACT_RETENTION_DAYS = 14` (only for soft-deleted projects or unreferenced artifacts; active project latest datasets are never auto-expired)
- `CLEANUP_COMPLETED_ARTIFACT_RETENTION_DAYS = 90` (applies only to superseded/soft-deleted project artifacts; never removes the latest mapped dataset of an active project)
- `CLEANUP_QUARANTINE_RECOVERY_DAYS = 7` (recovery window inside `lifecycle-quarantine/` before `ELIGIBLE_FOR_PURGE`)

All retention values are validated (`>= 1` hour / `>= 1` day). File age **alone** is never sufficient without DB state verification.

---

## 6. Active-Job & Concurrency Protection Strategy

1. **Cleanup Coordinator Lock:** Acquire PostgreSQL session advisory lock `pg_try_advisory_lock(hashtext('pipecraft_str02_cleanup'))` so two cleanup processes cannot run destructively at once (exit cleanly with a clear message if already locked).
2. **Pre-Action DB Revalidation:** Immediately before quarantining or purging any candidate `(workspace_id, project_id, storage_key)`, run a **short** read-only DB transaction checking:
   - No row in `platform.etl_jobs` for `(workspace_id, project_id)` has `status IN ('queued', 'validating', 'extracting', 'transforming', 'loading')`.
   - No row in `platform.project_execution_locks` for `project_id` has `expires_at > NOW()`.
   - No active `pending_uploads` (`expires_at >= NOW() - grace`), `datasets` (latest mapped per type in active project), or `etl_run_source_quality` row protects the key.
3. **No Long DB Locks During Storage I/O:** DB transactions close *before* calling `storage.copy_object()` / `storage.delete()`. If a worker claims a job between discovery and revalidation, revalidation aborts the candidate safely (`SKIPPED_ACTIVE_JOB`).

---

## 7. Workspace Isolation & Authorization Strategy

- Keys are parsed strictly against `^workspaces/(?P<ws>\d+)/projects/(?P<proj>\d+)/(datasets|quarantine)/...$`.
- Any key failing this pattern (or `validate_storage_key()`) is classified `UNKNOWN_OWNERSHIP` and skipped.
- CLI supports optional `--workspace-id <id>` filtering, scoping both prefix listing (`workspaces/<ws_id>/`) and DB queries.

---

## 8. Local & S3 Implementation Strategy

- **Staged Lifecycle:** `DISCOVERED -> VERIFIED -> QUARANTINED -> ELIGIBLE_FOR_PURGE -> PURGED`.
- **Quarantine (`cleanup --execute`):**
  1. Verify destination `lifecycle-quarantine/<key>` does **not** exist (`overwrite=False`).
  2. `copy_object(key, q_key, overwrite=False)`.
  3. Verify `exists(q_key)` and `get_size(q_key) == expected_size`.
  4. Write `q_key + ".lifecycle.json"` sidecar metadata.
  5. Delete original `key` (and expired `pending_uploads` row if applicable).
  6. If steps 2–4 fail, leave original intact (and clean up partial quarantine if needed).
- **Recovery (`cleanup --recover --key <original_key>`):**
  - Verifies original key does **not** already exist (`overwrite=False`), copies back from `lifecycle-quarantine/<original_key>`, verifies size, removes quarantine payload + sidecar.
- **Purge (`cleanup --purge --dry-run` / `--execute`):**
  - Separate explicit action; reads `.lifecycle.json`, checks `NOW() >= eligible_for_purge_at`, revalidates DB has no active/referencing records, then deletes payload + sidecar.

---

## 9. Concurrency & Failure-Recovery Strategy

- Mid-batch termination leaves already-quarantined objects safely in `lifecycle-quarantine/` with valid `.lifecycle.json` sidecars and un-processed objects intact in `workspaces/`. Reruns are idempotent.
- Storage `TransientStorageError` or `StoragePermissionError` skips the item, increments failure counts, and never treats an error as object absence.

---

## 10. Proposed Tests

1. **Storage Lifecycle (`Local` + mocked `S3`):** `iter_objects` pagination, `get_metadata`, `copy_object` (`overwrite=False` conflict), traversal rejection, `403`/`503` error handling.
2. **Orphan Detection & Retention:** All 10 states (active queued/running/retryable protection, completed/failed retention, unreferenced TX-2 orphan, expired `pending_uploads`, soft-deleted project, unknown ownership skipped).
3. **Quarantine, Recovery & Purge:** Metadata sidecar integrity, `--dry-run` zero mutations, `--execute` quarantine, `--recover` (including conflict when original exists), `--purge` recovery-window enforcement, idempotent reruns.
4. **Concurrency & Failures:** Two cleanup workers (`pg_try_advisory_lock`), job becoming active between discovery and revalidation, DB failure, S3 copy failure leaving original intact.
5. **Regression:** All existing `128` Python tests remain green.

---

## 11. Risks, Limitations & Unresolved Questions

- **Unresolved Question 1 (`JWT_SECRET_KEY` Coupling):** If `cleanup` loads `BackendSettings.from_env()` in `postgres` mode, `JWT_SECRET_KEY` is required (same as `4G4-01`). Should `cleanup` accept DB + storage settings directly or share `/etc/pipecraft/pipecraft.env`?
- **Limitation:** OS `TemporaryDirectory` cleanup (`pipecraft_job_*`) only inspects the local host's `tempfile.gettempdir()`, whereas `StorageBackend` cleanup covers shared local/S3 storage.
- **Limitation:** Live AWS S3 lifecycle validation remains pending AWS provisioning (`STR01-03`).

---

## 12. Database Schema Change Assessment

**No database schema change or migration is necessary.**
Existing tables (`platform.projects`, `platform.pending_uploads`, `platform.datasets`, `platform.etl_jobs`, `platform.project_execution_locks`, `metadata.etl_pipeline_runs`, `platform.etl_run_source_quality`, `platform.audit_logs`) already provide authoritative ownership, expiry, locking, and run status, while `.lifecycle.json` sidecars inside `lifecycle-quarantine/` persist quarantine/purge metadata and `pg_try_advisory_lock` provides single-runner concurrency protection without altering `pipecraft` or `pipecraft_test` schemas.
