# PipeCraft — `STR-02` Phase 3 Implementation Report

**Phase:** `STR-02` Phase 3 — Quarantine, Recovery & Purge
**Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `c514582f09d54c6e2460a982fa0e5e7f2e57aad6`
**Status:** **Completed — Implemented & Verified Against Temporary Storage / `pipecraft_test` Only (No Production Execution, No Commit/Push)**

---

## 1. Files Created & Modified

### Created
- `backend/app/storage/lifecycle.py` — `QuarantineManifest`, `StorageLifecycleService` (`quarantine`, `recover`, `purge`), `LifecycleActionItem`, `LifecycleExecutionReport`, and DB revalidation helpers.
- `tests/test_lifecycle_execution.py` — 6 comprehensive tests (7 parametrized cases) covering quarantine, recovery, purge, crash recovery at every stage, advisory lock/DB/storage failures, and CLI end-to-end flows.
- `docs/STR02_PHASE3_IMPLEMENTATION_REPORT.md` — This report.
- `docs/STR02_PHASE3_INDEPENDENT_AUDIT.md` — Independent Phase 3 audit report.

### Modified
- `src/main.py` — Extended `cleanup` CLI with `--dry-run` (default), `--execute`, `--recover`, `--purge`, `--key`, `--workspace-id`, `--page-size`, `--batch-size`, and `--limit`.
- `tests/test_lifecycle_discovery.py` — Updated parser test (`test_cli_cleanup_dry_run_and_rejects_ambiguous_flags`) to verify mutual exclusion of `--recover`/`--purge` and `--dry-run`/`--execute`.

---

## 2. Staged Lifecycle & Manifest Format

- **Quarantine Flow:** `DISCOVERED -> VERIFIED -> QUARANTINED`
  1. Acquires `CleanupAdvisoryLock` (`pg_try_advisory_lock(hashtext('pipecraft_str02_cleanup'))`).
  2. Discovers eligible candidates via `LifecycleDiscoveryService`.
  3. Revalidates DB ownership, active/retryable jobs, execution locks, and active dataset/upload status immediately before mutation.
  4. Verifies source metadata & SHA-256; copies to `lifecycle-quarantine/<original_key>` (`overwrite=False`).
  5. Verifies destination existence, size, and SHA-256.
  6. Writes and reads back `lifecycle-quarantine/<original_key>.lifecycle.json` (`QuarantineManifest` v1: `manifest_version`, `original_key`, `quarantine_key`, `workspace_id`, `project_id`, `classification`, `size_bytes`, `sha256`, `original_last_modified`, `quarantined_at`, `eligible_for_purge_at`, `cleanup_execution_id`, `reason`, and optional IDs; zero secrets or file contents).
  7. Revalidates DB state a final time before deleting `original_key` (and expired `pending_uploads` row if applicable).

- **Interrupted-Operation Recovery:**
  - Copy succeeded, manifest failed -> rerun detects matching SHA-256/size at `quarantine_key` without manifest, writes & verifies manifest, then deletes original.
  - Manifest succeeded, original delete failed -> rerun detects verified manifest & matching payload, revalidates DB, and deletes original.
  - Unrelated object at destination -> refuses overwrite (`FAILED`), preserves both copies.
  - Recovery copy succeeded, quarantine cleanup failed -> rerun detects identical restored `original_key` and cleans up quarantine + manifest idempotently.

- **Recovery & Purge:**
  - `recover()` validates manifest version/ownership/SHA-256, checks DB project ownership, refuses to overwrite unrelated existing destinations, verifies restored size + SHA-256, and only then removes quarantine + manifest.
  - `purge()` is strictly separate, validates manifest + DB protection, enforces `RetentionPolicy.quarantine_recovery_days` (`7` days default, UTC-aware), and deletes `quarantine_key` before `manifest_key`.

---

## 3. CLI Behavior (`python -m src.main cleanup`)

- `cleanup --dry-run` (default) / `cleanup --execute`
- `cleanup --recover --dry-run` / `cleanup --recover --execute [--key <original_key>]`
- `cleanup --purge --dry-run` / `cleanup --purge --execute`
- `--recover` and `--purge` are mutually exclusive; `--dry-run` and `--execute` are mutually exclusive; `--key` is restricted to `--recover`.

---

## 4. Verification Results

- **Focused Phase 1–3 & STR-01 suite** (`.venv/bin/pytest tests/test_lifecycle_execution.py tests/test_lifecycle_discovery.py tests/test_storage_lifecycle.py tests/test_s3_storage_and_worker.py -v`): **59 passed** in 3.94s.
- **Full Python test suite** (`.venv/bin/pytest -q`): **179 passed, 1 warning** (`StarletteDeprecationWarning`) in 11.73s.
- **`git diff --check`**: Exited `0`.
- **Database / AWS / Storage Safety:** Zero production `pipecraft` changes, zero migrations, zero `.env` edits, zero live AWS calls, and zero mutations to real project storage.
