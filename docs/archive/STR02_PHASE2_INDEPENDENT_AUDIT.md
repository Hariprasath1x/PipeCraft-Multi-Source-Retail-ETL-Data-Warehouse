# PipeCraft — `STR-02` Phase 2 Independent Audit Report

**Audit Target:** `STR-02` Phase 2 — Candidate Discovery & Retention
**Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `c514582f09d54c6e2460a982fa0e5e7f2e57aad6`
**Decision:** **APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

---

## 1. Files Audited

- `backend/app/storage/retention.py`
- `backend/app/storage/coordination.py`
- `backend/app/storage/discovery.py`
- `src/main.py`
- `tests/test_lifecycle_discovery.py`

---

## 2. Verification of Phase 2 Requirements

- **Zero Storage/DB Mutations:** `LifecycleDiscoveryService` only calls `StorageBackend.iter_objects()` and (when `include_quarantined=True`) `StorageBackend.get_bytes()` on `.lifecycle.json` sidecars. `src/main.py` exposes `cleanup --dry-run` with `required=True` and rejects `--execute`, `--purge`, and `--recover`.
- **Active-Job & Lock Protection:** Verified `etl_jobs` (`queued`, `validating`, `extracting`, `transforming`, `loading`, and `attempt_count < max_attempts`) and `project_execution_locks` (`expires_at > now_utc`) are checked before classifying any managed artifact.
- **Ambiguous / Missing Ownership Safety:** Missing `projects` or `etl_pipeline_runs` rows, workspace/project ID mismatches, and unmanaged paths all resolve to `UNKNOWN_OWNERSHIP` with `protected=True` and `eligible_for_action=False`.
- **DB Lock & Memory Discipline:** `CleanupAdvisoryLock` uses `pg_try_advisory_lock(hashtext('pipecraft_str02_cleanup'))` on a dedicated session connection and fails closed when contended or on DB outage. Batch DB queries open and close short read-only connections after each storage batch.

---

## 3. Audit Findings

### `STR02-P2-01` — No-op placeholder SQL query in `_load_batch_db_context()`
- **Severity:** **P3**
- **Location:** `backend/app/storage/discovery.py:165-174`
- **Impact:** Dead `select(...).where(False)` loop executes zero rows and has no functional impact, but adds minor clutter.
- **Recommendation:** Remove the dead query block during Phase 3 cleanup.
- **Blocking Phase 3?:** **No.**

### `STR02-P2-02` — Temp directory `remaining_limit` counted prior to `workspace_id` filtering
- **Severity:** **P3**
- **Location:** `backend/app/storage/discovery.py:451-458`
- **Impact:** When `--workspace-id` and `--limit` are both specified and OS temp contains `pipecraft_job_*` dirs for other workspaces, `remaining_limit` may truncate before inspecting all workspace-matching temp dirs.
- **Recommendation:** Count `remaining_limit` after workspace filtering in `_discover_temp_candidates`.
- **Blocking Phase 3?:** **No.**

---

## 4. Test & Git Evidence

- **Phase 2 discovery tests** (`.venv/bin/pytest tests/test_lifecycle_discovery.py -v`): **7 passed** in 0.86s.
- **Full Python test suite** (`.venv/bin/pytest -q`): **173 passed, 1 warning** (`StarletteDeprecationWarning`) in 11.76s.
- **`git diff --check`**: Exited `0`.
- **Unresolved P0/P1 findings:** **0**.
