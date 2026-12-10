# PipeCraft — `STR-02` Final Independent Audit Report

**Audit Target:** Complete `STR-02` (Phases 1–4) — Storage Lifecycle Management & Orphan Artifact Cleanup
**Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `c514582f09d54c6e2460a982fa0e5e7f2e57aad6`
**Completion Decision:** **STR-02 READY WITH DOCUMENTED LIMITATIONS**

---

## 1. Scope of Independent Code Inspection

- **Phase 1 Storage & Config:** `backend/app/storage/base.py`, `local.py`, `s3.py`, `backend/app/config.py`
- **Phase 2 Discovery, Retention & Coordination:** `backend/app/storage/retention.py`, `coordination.py`, `discovery.py`
- **Phase 3 Quarantine, Recovery & Purge:** `backend/app/storage/lifecycle.py`
- **CLI Integration:** `src/main.py`
- **Tests:** `tests/test_storage_lifecycle.py`, `tests/test_lifecycle_discovery.py`, `tests/test_lifecycle_execution.py`, `tests/test_s3_storage_and_worker.py`
- **Documentation:** `docs/STR02_STORAGE_LIFECYCLE_DESIGN.md`, `docs/STR02_OPERATIONS_RUNBOOK.md`, and Phase 1–3 reports/audits.

---

## 2. Verification of Core Safety Guarantees

1. **Dry-Run Zero Mutation:** Verified in `src/main.py:190-203` (`dry_run = not args.execute` defaults to `True`; routes `cleanup --dry-run` to `LifecycleDiscoveryService.discover()` which performs zero `put_bytes`, `copy_object`, `delete`, or DB writes) and in `lifecycle.py:349-364, 616-620, 745-755` (`dry_run=True` returns `DRY_RUN` items without mutating storage or DB).
2. **Local Atomic No-Overwrite:** Verified `backend/app/storage/local.py:219-232` uses `os.link(tmp_path, dst_path)` for `overwrite=False` (translating `FileExistsError` -> `StorageConflictError`) and never falls back to `os.replace()`.
3. **Quarantine, Recovery & Purge Safety:** Verified pre-mutation and post-manifest DB revalidation (`lifecycle.py:217-293, 553-574`), SHA-256 + size verification, crash-resume across every transition, and `quarantine_recovery_days = 7` enforcement in `purge()`.
4. **CLI Exit Codes & Secret Hygiene:** Verified `0` on success, `1` on partial item failure (`failed_count > 0`) or fatal error, `2` on invalid args (`--key` without `--recover`, `argparse` mutual exclusion), and zero credentials in stdout/manifests.

---

## 3. Audit Findings

### `STR02-FINAL-01` — Cooperative S3 `overwrite=False` check-then-copy limitation
- **Severity:** **P2**
- **Location:** `backend/app/storage/s3.py:259-297`, `backend/app/storage/coordination.py:22-96`
- **Failure Scenario:** An external non-PipeCraft writer creates or modifies `lifecycle-quarantine/...` in S3 between `head_object` (`s3.py:287`) and `copy_object` (`s3.py:294`) without holding `pg_try_advisory_lock`.
- **Impact:** PipeCraft's advisory lock coordinates PipeCraft cleanup runners, but cannot prevent concurrent writes from unrelated external S3 clients.
- **Remediation:** Documented in `s3.py`, `coordination.py`, and `docs/STR02_OPERATIONS_RUNBOOK.md`.
- **Blocks STR-02 Closure?:** **No** (documented architectural limitation).

### `STR02-FINAL-02` — Live AWS S3 & IAM validation pending infrastructure provisioning
- **Severity:** **P3**
- **Location:** `backend/app/storage/s3.py`, `tests/test_storage_lifecycle.py`, `tests/test_lifecycle_discovery.py`, `tests/test_lifecycle_execution.py`
- **Failure Scenario:** Real AWS S3 endpoints, IAM policies, and KMS/SSE-S3 permissions have not been exercised against a live bucket (`STR01-03`).
- **Impact:** All S3 behavior is verified against in-memory `_LifecycleFakeS3Client` and `MagicMock` rather than live AWS.
- **Remediation:** Execute smoke validation against a staging S3 bucket during AWS provisioning.
- **Blocks STR-02 Closure?:** **No** (explicitly deferred pending AWS provisioning).

### `STR02-FINAL-03` — In-memory SHA-256 computation & 5 GiB S3 single-copy limit
- **Severity:** **P3**
- **Location:** `backend/app/storage/lifecycle.py:451, 487, 675, 718`, `backend/app/storage/s3.py:27, 281-286`
- **Failure Scenario:** Objects > 5 GiB fail fast on S3 `copy_object`; large objects would load bytes into memory for SHA-256.
- **Impact:** Negligible for PipeCraft's CSV dataset sizes (`MAX_UPLOAD_SIZE_MB=10` default).
- **Remediation:** Stream SHA-256 and add multipart `upload_part_copy` only if large binary artifacts are introduced later.
- **Blocks STR-02 Closure?:** **No.**

---

## 4. Explicit Verification Matrix

1. **Locally implemented and tested:**
   - `LocalStorageBackend.iter_objects`, `get_metadata`, `copy_object` (including atomic `os.link` no-overwrite concurrency & symlink escape protection).
   - `StorageSettings.from_env()` JWT-free configuration isolation.
   - `RetentionPolicy`, `evaluate_retention()`, `LifecycleDiscoveryService`, `StorageLifecycleService` (`quarantine`, `recover`, `purge`), crash-recovery transitions, and `python -m src.main cleanup` CLI against temporary local storage and `pipecraft_test` PostgreSQL (`CleanupAdvisoryLock`).
2. **Mocked and tested:**
   - `S3StorageBackend` pagination, metadata, error translation, 5 GiB guard, and full `quarantine` / `recover` / `purge` lifecycle using `_LifecycleFakeS3Client` and `MagicMock`.
   - DB outage (`OperationalError`) and storage outage (`TransientStorageError`) handling.
3. **Requires real infrastructure validation:**
   - Live AWS S3 bucket listing, server-side `CopyObject`, `DeleteObject`, and IAM permission boundaries (`STR01-03`).
   - Production systemd/cron scheduling for `cleanup --execute` / `--purge`.
4. **Not implemented (intentionally out of scope):**
   - S3 multipart `upload_part_copy` for objects > 5 GiB.
   - Streaming chunked SHA-256 hashing.
   - Automated background scheduler for cleanup (CLI-driven by design).

---

## 5. Final Verification Results

- **Focused STR-01 & STR-02 tests**: **59 passed** in 3.94s.
- **Full Python test suite**: **179 passed, 1 warning** (`StarletteDeprecationWarning`) in 11.73s.
- **`git diff --check`**: Exited `0`.
- **Unresolved P0/P1 findings:** **0**.
