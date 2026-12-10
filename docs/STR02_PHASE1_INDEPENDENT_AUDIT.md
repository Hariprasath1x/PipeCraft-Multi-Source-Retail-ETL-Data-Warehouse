# PipeCraft — `STR-02` Phase 1 Independent Implementation Audit

**Audit Target:** `STR-02` Phase 1 — Storage Lifecycle Abstraction
**Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `c514582f09d54c6e2460a982fa0e5e7f2e57aad6`
**Decision:** **APPROVED WITH NON-BLOCKING RECOMMENDATIONS** (Updated after P1 Remediation & Re-inspection)

---

## 1. Scope & Files Inspected

- `backend/app/storage/base.py` (lines 1–170)
- `backend/app/storage/local.py` (lines 1–238)
- `backend/app/storage/s3.py` (lines 1–304)
- `backend/app/config.py` (lines 1–265)
- `tests/test_storage_lifecycle.py` (lines 1–545)
- `tests/test_s3_storage_and_worker.py`
- `docs/STR02_PHASE1_IMPLEMENTATION_REPORT.md`

---

## 2. Area-by-Area Audit Summary

### A. No-Overwrite Guarantees
- **Local (`LocalStorageBackend.copy_object(..., overwrite=False)`):** **DEFECT FOUND (`STR02-P1-01`, P1).** The implementation checks `dst_path.exists()` (`local.py:189, 212`) and then calls `os.replace(tmp_path, dst_path)` (`local.py:216`). `os.replace()` unconditionally overwrites an existing destination on POSIX, creating a TOCTOU race between two concurrent callers. Demonstrated deterministically by `test_local_copy_overwrite_false_concurrent_race`.
- **S3 (`S3StorageBackend.copy_object(..., overwrite=False)`):** **LIMITATION (`STR02-P1-02`, P2).** Uses `self.exists(clean_dst)` (`head_object`) followed by `self._client.copy_object(...)` (`s3.py:276-289`). Without a conditional header (or distributed lock such as Phase 2's PostgreSQL advisory lock), concurrent S3 writers have a check-then-copy race.

### B. Local Filesystem Security
- Symlink escapes (`workspaces/1/projects/1/datasets/escape_file.csv -> outside`, `workspaces/2 -> outside_dir`) are blocked in `iter_objects()`, `get_metadata()`, and `copy_object()` via `os.walk(..., followlinks=False)`, `candidate.is_symlink()`, and `.resolve().is_relative_to(self.root_dir)` (verified by `test_local_symlink_escape_attempts_blocked`).
- Prefix validation rejects `..`, `.`, `\`, `\x00`, `//`, and leading `/`. Trailing `/` preserves workspace boundary isolation (`workspaces/1/` vs `workspaces/10/`).
- Permission errors translate to `StoragePermissionError`, and failed copies clean up `.pipecraft_copy_*` temp files while preserving the source.

### C. S3 Behavior
- `iter_objects()` uses lazy `list_objects_v2` pagination (`MaxKeys=page_size`, `ContinuationToken`), strips `self.prefix`, skips directory markers, and does not fabricate missing `LastModified` timestamps.
- `CopySource` is passed as a `dict` (`{"Bucket": ..., "Key": ...}`), so botocore handles URL-encoding of special characters safely.
- **Large-object limitation (`STR02-P1-03`, P3):** `S3StorageBackend.copy_object()` uses single-request `copy_object`, which AWS S3 caps at **5 GiB**; this limit is not documented in `s3.py` or `STR02_PHASE1_IMPLEMENTATION_REPORT.md`.

### D. Interface Consistency & E. Configuration Isolation
- `StoredObjectSummary`, `StorageConflictError`, UTC timestamps, missing `last_modified` (`None`), and error translations (`StorageObjectNotFoundError`, `StoragePermissionError`, `TransientStorageError`) are consistent across both backends.
- `StorageSettings.from_env()` loads local/S3 storage settings without requiring `JWT_SECRET_KEY`, while `BackendSettings.from_env()` continues to reject missing/invalid `JWT_SECRET_KEY` in `postgres` and `production` modes. No secrets are logged and `.env` was not modified.

---

## 3. Audit Findings

### `STR02-P1-01` — Non-atomic `overwrite=False` check in `LocalStorageBackend.copy_object()` — **RESOLVED**
- **Severity:** **P1** (Fixed)
- **Location:** `backend/app/storage/local.py:194-243`
- **Remediation Verified:**
  - When `overwrite=False`, `LocalStorageBackend.copy_object()` now publishes `tmp_path` atomically via `os.link(tmp_path, dst_path)` (`local.py:219-232`), translating `FileExistsError` to `StorageConflictError`, `PermissionError` to `StoragePermissionError`, and `OSError` to `StorageError` without ever falling back to `os.replace()`.
  - `tmp_path` is unlinked in `finally` (`local.py:242-243`), leaving the published `dst_path` intact.
  - `dst_path.parent.resolve().is_relative_to(self.root_dir)` is re-verified after `mkdir` (`local.py:195-196`).
  - Verified by `test_local_copy_overwrite_false_concurrent_race` (10/10 runs), `test_local_copy_unsupported_hardlink_fails_safely_without_replacing_dest`, and `test_local_copy_existing_dest_preserves_contents_and_cleans_temp`.
- **Remaining Limitation:** Filesystems without hard-link support fail closed with `StorageError`.
- **Blocking Phase 2?:** **No (Resolved).**

### `STR02-P1-02` — Check-then-copy TOCTOU window in `S3StorageBackend.copy_object(..., overwrite=False)` — **DOCUMENTED**
- **Severity:** **P2**
- **Location:** `backend/app/storage/s3.py:259-297`
- **Remediation Verified:** `S3StorageBackend.copy_object()` explicitly documents that `overwrite=False` is best-effort against concurrent external writers (conditional `IfNoneMatch` on `CopyObject` is not uniformly supported across S3-compatible providers) and requires cooperative external coordination (Phase 2 PostgreSQL advisory lock, failing closed if unavailable).
- **Blocking Phase 2?:** **No.**

### `STR02-P1-03` — 5 GiB S3 single-request `CopyObject` limit — **DOCUMENTED & GUARDED**
- **Severity:** **P3**
- **Location:** `backend/app/storage/s3.py:27, 259-290`
- **Remediation Verified:** Documented the 5 GiB single-request `CopyObject` limit (`_MAX_S3_SINGLE_COPY_BYTES`) and added a fail-fast check before any destination mutation, verified by `test_s3_copy_rejects_objects_over_5gib_without_modifying_source_or_dest`. Multipart copy is not needed for PipeCraft's CSV workloads.
- **Blocking Phase 2?:** **No.**

---

## 4. Test Execution Results (Post-Remediation)

- **Focused tests** (`.venv/bin/pytest tests/test_storage_lifecycle.py tests/test_s3_storage_and_worker.py -v`):
  - **46 passed** in 0.94s (`38` in `tests/test_storage_lifecycle.py`, `8` in `tests/test_s3_storage_and_worker.py`).
- **Repeated concurrency test** (10 iterations of `test_local_copy_overwrite_false_concurrent_race`):
  - **10/10 passed**.
- **Full Python test suite** (`.venv/bin/pytest -q`):
  - **166 passed, 1 warning** (`StarletteDeprecationWarning` on `httpx`) in 10.45s.
