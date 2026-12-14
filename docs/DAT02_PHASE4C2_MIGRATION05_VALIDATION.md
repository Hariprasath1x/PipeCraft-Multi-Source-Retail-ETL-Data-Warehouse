# PipeCraft — `DAT-02` Phase 4C-2: Migration 05 Validation Report

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `52d4256ff8daf117125a66aa236fa7eaa5c35383`
**Target Database:** `pipecraft` (PostgreSQL `16.15 (Homebrew)`, local macOS)
**Final Decision:** **`PASS`** *(Migration `05` applied and validated cleanly; `pipecraft` now has Migrations `03`, `04`, and `05` complete.)*

---

## 1. Authorization & Scope

- **Authorized:** Application and validation of `sql/ddl/05_data_quality_persistence.sql` on local `pipecraft` only.

---

## 2. Preflight & Backup Verification

- **Git Baseline:** `main` at `52d4256ff8daf117125a66aa236fa7eaa5c35383`, equal to `origin/main`.
- **Phase 4B Backup:** `/Users/hariprasathc/pipecraft_backups/dat02_rehearsal/pipecraft_phase4b_20261214_160603.dump`
  - SHA-256: `8b40d6bc54ab585fd6582c808f01573a41917b02a0a694c6166815dfe96ee818`
  - `pg_restore --list`: Exited `0` (`140` lines).
- **Database & Writer Preflight:** `pipecraft` on M04 (`has_m04=t`, `has_m05=f`, `other_sessions=0`, `NO_ACTIVE_PIPECRAFT_PROCESSES`).
- **Pre-M05 Parity Baseline:** Saved `16` M04 base tables to `/Users/hariprasathc/pipecraft_backups/dat02_rehearsal/phase4c2_pre_m05_parity.txt`.

---

## 3. Migration 05 Execution

- **Command:** `psql -X -v ON_ERROR_STOP=1 -d pipecraft -f sql/ddl/05_data_quality_persistence.sql`
- **Output:** `BEGIN`, `CREATE TABLE`, `CREATE INDEX`, `CREATE TABLE`, `CREATE INDEX`, `COMMIT` (exit `0`).

---

## 4. Schema, Readiness & Functional Validation

- **Schema Validation:**
  - `has_m04=t`, `has_m05_q=t` (`platform.etl_run_source_quality`), `has_m05_r=t` (`platform.etl_rejected_records`).
  - All `9` indexes across `etl_jobs`, `etl_run_source_quality`, and `etl_rejected_records` verified present.
- **Readiness Check:** `SqlAlchemyPlatformRepository(engine).verify_schema_ready()` on `pipecraft` -> **`OK`** (recognizes M03, M04, and M05).
- **Rolled-Back Functional & Referential-Integrity Validation:**
  - Inserted disposable `etl_run_source_quality` and `etl_rejected_records` rows linked to `run_id=1` inside a rolled-back transaction (`tx.rollback()`).
  - Verified invalid composite FK `(999, 999, run_id)` rejected (`IntegrityError`), and duplicate `(ws, proj, run_id, source_name, row_number)` rejected (`IntegrityError`).
  - **Cleanup Verified:** `quality_rows=0`, `rejected_rows=0` in `pipecraft`.
- **Data Preservation:**
  - `diff -u` across all `16` pre-existing M04 base tables exited `0` (`16_TABLES_PARITY_OK`).

---

## 5. Regression Test Results

- **Pre-migration:** `.venv/bin/pytest tests/test_data_quality.py tests/test_postgres_platform_repo.py tests/test_health_readiness.py -q` -> **19 passed, 1 warning** in 3.53s.
- **Post-migration:** `.venv/bin/pytest -q` -> **179 passed, 1 warning** (`StarletteDeprecationWarning`) in 11.96s.

---

## 6. Confirmation

Migration `04` remains intact (`has_m04=t`), `.env` remains unchanged (`PLATFORM_PERSISTENCE=memory`), and no ETL jobs or workers were started against `pipecraft`.
