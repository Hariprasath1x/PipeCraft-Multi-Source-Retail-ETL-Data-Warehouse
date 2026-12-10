# PipeCraft — `STR-02` Phase 3 Independent Audit Report

**Audit Target:** `STR-02` Phase 3 — Quarantine, Recovery & Purge
**Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `c514582f09d54c6e2460a982fa0e5e7f2e57aad6`
**Decision:** **APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

---

## 1. Files Inspected

- `backend/app/storage/lifecycle.py` (lines 1–787)
- `src/main.py` (lines 34–200)
- `tests/test_lifecycle_execution.py` (lines 1–328)
- `tests/test_lifecycle_discovery.py`

---

## 2. Independent Verification Summary

- **Advisory Lock & Fail-Closed Coordination:** `quarantine()`, `recover()`, and `purge()` all acquire `CleanupAdvisoryLock(self._engine)` before any discovery or storage mutation and fail closed (`CleanupLockError` / `DiscoveryDatabaseError`) when contended or when PostgreSQL is unavailable. S3 best-effort `overwrite=False` limitation remains accurately documented and mitigated by cooperative advisory locking.
- **Pre-Mutation & Post-Manifest Revalidation:** `_revalidate_candidate_for_quarantine()` (`lifecycle.py:217-293`) checks `projects`, `etl_jobs` (active & retryable), `project_execution_locks`, `datasets`, and `pending_uploads` both before copying and again (`lifecycle.py:553-574`) after manifest verification before deleting the original key.
- **Never Lose Only Valid Copy:** Verified across all failure paths (`copy_object` failure, size/SHA-256 mismatch, manifest write/verify failure, original delete failure, recovery conflict, and purge before 7-day window). Crash recovery at every transition is idempotent.
- **CLI Safety:** `src/main.py` defaults to `dry_run=True`, enforces mutual exclusion between `--recover` and `--purge` and between `--dry-run` and `--execute`, never prints secrets, and exits non-zero on failures.

---

## 3. Audit Findings

### `STR02-P3-01` — In-memory SHA-256 computation in `StorageLifecycleService`
- **Severity:** **P3**
- **Location:** `backend/app/storage/lifecycle.py:451, 487, 675, 718`
- **Impact:** `get_bytes()` reads the payload into memory for SHA-256 verification. Acceptable for PipeCraft's CSV sizes (`MAX_UPLOAD_SIZE_MB=10` default), but would increase memory usage if large objects were ever added.
- **Recommendation:** Stream SHA-256 in chunks if PipeCraft later raises upload size limits significantly.
- **Blocking?:** **No.**

---

## 4. Test & Git Evidence

- **Focused Phase 1–3 & STR-01 tests**: **59 passed** in 3.94s.
- **Full Python test suite**: **179 passed, 1 warning** (`StarletteDeprecationWarning`) in 11.73s.
- **`git diff --check`**: Exited `0`.
- **Unresolved P0/P1 findings:** **0**.
