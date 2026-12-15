# PipeCraft — `DAT-02` Phase 4C-1: Migration 04 Validation Report

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `658e315fd97144f5e08edd66f830c4edd323d88f`
**Target Database:** `pipecraft` (PostgreSQL `16.15 (Homebrew)`, local macOS)
**Final Decision:** **`PASS`** *(Migration `04` applied and validated cleanly; Migration `05` was NOT executed.)*

---

## 1. Authorization & Scope

- **Authorized:** Application and validation of `sql/ddl/04_worker_claim_ownership.sql` on local `pipecraft` only.
- **Out of Scope / Not Executed:** `sql/ddl/05_data_quality_persistence.sql` (reserved for Phase 4C-2).

---

## 2. Preflight & Backup Verification

- **Git Baseline:** `main` at `658e315fd97144f5e08edd66f830c4edd323d88f`, equal to `origin/main`.
- **Phase 4B Backup:** `/Users/hariprasathc/pipecraft_backups/dat02_rehearsal/pipecraft_phase4b_20261214_160603.dump`
  - SHA-256: `8b40d6bc54ab585fd6582c808f01573a41917b02a0a694c6166815dfe96ee818`
  - `pg_restore --list`: Exited `0` (`140` lines).
- **Database & Writer Preflight:** `pipecraft` on M03 (`has_m04=f`, `has_m05=f`, `other_sessions=0`, `NO_ACTIVE_PIPECRAFT_PROCESSES`).
- **Pre-M04 Parity Baseline:** Saved `16` M03 base tables to `/Users/hariprasathc/pipecraft_backups/dat02_rehearsal/phase4c1_pre_m04_parity.txt`.

---

## 3. Migration 04 Execution

- **Command:** `psql -X -v ON_ERROR_STOP=1 -d pipecraft -f sql/ddl/04_worker_claim_ownership.sql`
- **Output:** `BEGIN`, `ALTER TABLE`, `CREATE INDEX`, `COMMIT` (exit `0`).

---

## 4. Post-Migration Validation

- **Schema Validation:**
  - `platform.etl_jobs.claim_generation`: `bigint`, `NOT NULL`, default `0`.
  - `platform.etl_jobs.claim_token`: `character varying`, nullable.
  - `idx_etl_jobs_claim_lookup`: `CREATE INDEX idx_etl_jobs_claim_lookup ON platform.etl_jobs USING btree (status, worker_heartbeat_at, created_at, job_id)`.
  - `has_m05 = f` (Migration `05` structures remain absent).
- **Readiness & Rolled-Back Ownership Check:**
  - `SqlAlchemyPlatformRepository(engine).verify_schema_ready()` recognized M04 as present and raised `RuntimeError` specifically for missing M05 (`PostgreSQL data quality schema (migration 05) is missing. Apply sql/ddl/05_data_quality_persistence.sql first.`).
  - Rolled-back transaction on `pipecraft` verified `claim_token`/`claim_generation` increment (`1`) and stale-claim rejection (`0` rows updated), leaving `platform.etl_jobs` at `0` rows.
- **Data Preservation:**
  - `diff -u` across all `15` unchanged M03 base tables exited `0` (`15_TABLES_PARITY_OK`).
  - `platform.etl_jobs` row count remained `0` (shape intentionally updated by M04).

---

## 5. Regression Test Results

- **Pre-migration:** `.venv/bin/pytest tests/test_worker_and_jobs.py tests/test_worker_supervision.py tests/test_health_readiness.py -q` -> **25 passed, 1 warning** in 3.68s.
- **Post-migration:** `.venv/bin/pytest tests/test_worker_and_jobs.py tests/test_worker_supervision.py tests/test_health_readiness.py -q` -> **25 passed, 1 warning** (`StarletteDeprecationWarning`) in 3.04s.

---

## 6. Explicit Non-Execution Statement

**Migration `05` (`sql/ddl/05_data_quality_persistence.sql`) was NOT executed.** Waiting for explicit authorization before Phase 4C-2.
