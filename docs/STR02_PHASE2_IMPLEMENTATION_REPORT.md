# PipeCraft — `STR-02` Phase 2 Implementation Report

**Phase:** `STR-02` Phase 2 — Candidate Discovery & Retention
**Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `c514582f09d54c6e2460a982fa0e5e7f2e57aad6`
**Status:** **Completed — Dry-Run Discovery Only (No Storage/DB Mutations, No Commit/Push)**

---

## 1. Files Created & Modified

### Created
- `backend/app/storage/retention.py` — `LifecycleClassification`, `RetentionPolicy`, `RetentionDecision`, `normalize_utc()`, and `evaluate_retention()`.
- `backend/app/storage/coordination.py` — `CleanupAdvisoryLock` using `pg_try_advisory_lock(hashtext('pipecraft_str02_cleanup'))` and `CleanupLockError`.
- `backend/app/storage/discovery.py` — `LifecycleDiscoveryService`, `LifecycleCandidate`, `DiscoveryReport`, `DiscoveryDatabaseError`, and batch DB context loading.
- `tests/test_lifecycle_discovery.py` — 7 comprehensive tests covering all classifications, retention rules, active-job/lock protection, workspace isolation, missing project/run safety, outage handling, advisory lock contention, and `cleanup --dry-run`.
- `docs/STR02_PHASE2_IMPLEMENTATION_REPORT.md` — This report.
- `docs/STR02_PHASE2_INDEPENDENT_AUDIT.md` — Independent Phase 2 audit report.

### Modified
- `src/main.py` — Added `cleanup --dry-run` subcommand (`--workspace-id`, `--page-size`, `--batch-size`, `--limit`) without `--execute`, `--purge`, or `--recover`.

---

## 2. Candidate Discovery & Active-Job Protection

- `LifecycleDiscoveryService.discover()` scans storage via `StorageBackend.iter_objects(prefix, page_size=page_size)` in bounded batches (`batch_size`, optional `max_candidates`) without loading an entire bucket into memory and without holding DB locks during storage I/O.
- For each batch, a short read-only DB connection queries `platform.projects`, `platform.etl_jobs`, `platform.project_execution_locks`, `platform.pending_uploads`, `platform.datasets`, `platform.etl_run_source_quality`, and `metadata.etl_pipeline_runs`.
- **Protected artifacts** (`protected=True`, `eligible_for_action=False`):
  - `PROTECTED_ACTIVE_JOB` (`queued`, `validating`, `extracting`, `transforming`, `loading`, or active `project_execution_locks`).
  - `PROTECTED_RETRYABLE_JOB` (`status != 'completed'` and `attempt_count < max_attempts`).
  - `ACTIVE_REFERENCED` (unexpired `pending_uploads`, latest `dataset_id` per `(project_id, dataset_type)` in active projects).
  - `UNKNOWN_OWNERSHIP` (unmanaged keys, workspace/project ownership mismatches, missing project or run records, missing `.lifecycle.json` sidecar).

---

## 3. Retention Policy & Advisory Lock Coordination

- `RetentionPolicy` validates all thresholds `>= 1` (`incomplete_upload_grace_hours=1`, `reserved_upload_grace_hours=24`, `unreferenced_grace_hours=24`, `temp_dir_grace_hours=6`, `failed_artifact_retention_days=14`, `completed_artifact_retention_days=90`, `quarantine_recovery_days=7`).
- `evaluate_retention()` enforces UTC-aware comparisons, never fabricates missing timestamps (`None` -> `eligible=False`), and never marks `UNKNOWN_OWNERSHIP` or protected artifacts eligible.
- `CleanupAdvisoryLock` acquires `pg_try_advisory_lock(hashtext('pipecraft_str02_cleanup'))` on a dedicated connection, fails closed on contention or DB error, and unlocks/closes reliably in `__exit__`.

---

## 4. Database Schema Policy

**No database migration was required or applied.** All discovery queries use existing `platform.*` and `metadata.*` tables.

---

## 5. Verification Results

- **Phase 2 discovery tests** (`.venv/bin/pytest tests/test_lifecycle_discovery.py -v`): **7 passed** in 0.86s.
- **Full Python test suite** (`.venv/bin/pytest -q`): **173 passed, 1 warning** (`StarletteDeprecationWarning`) in 11.76s.
- **`git diff --check`**: Exited `0`.
