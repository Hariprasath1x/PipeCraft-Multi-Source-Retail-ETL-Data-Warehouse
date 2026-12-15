# PipeCraft — `DAT-02` Phase 4A: Production Preflight & Backup/Restore Readiness

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / HEAD:** `main` at `5adc86f1277854ea52622e37b3c4ff3cdbcea2ee` (`origin/main` synchronized)
**Mode:** **READ-ONLY PREPARATION ONLY — PRODUCTION MIGRATION NOT AUTHORIZED**
**Phase 4A Decision:** **`READY FOR SEPARATE PHASE 4B AUTHORIZATION`** *(Preparation decision only; does not authorize Phase 4B backup/restore execution or Phase 4C production migrations.)*

---

## 1. Executive Summary

All read-only preflight checks, M03 schema validations, and backup/restore procedure reviews for `pipecraft` have been completed. `pipecraft` remains cleanly on Migration `03` (`16` base tables, `has_m04=false`, `has_m05=false`, 0 non-operator sessions at inspection time). **No migrations, backups, restores, service stops, or HBA edits were executed.**

---

## 2. Verified Current Environment

- **Host Environment:** Local macOS (`aarch64-apple-darwin25.6.0`), PostgreSQL `16.15 (Homebrew)` — **not** the proposed Linux `systemd`/`nginx` host (`deploy/systemd/*.service`, `deploy/nginx/pipecraft.conf`).
- **Operator Role & HBA File:** `current_user = hariprasathc`, `hba_file = /opt/homebrew/var/postgresql@16/pg_hba.conf`.
- **Database Sizes & States (Read-Only):**
  - `pipecraft`: `9023 kB`, `16` base tables, `has_m04=false`, `has_m05=false`, `0` non-operator sessions.
  - `pipecraft_test`: `18` base tables, `has_m04=true`, `has_m05=true`.
  - `pipecraft_dat02_rehearsal`: `18` base tables, `has_m04=true`, `has_m05=true`.

---

## 3. Repository & Git State

- **HEAD & Remote:** `main` at `5adc86f1277854ea52622e37b3c4ff3cdbcea2ee` (`docs: finalize DAT-02 Phase 3 migration preparation`), equal to `origin/main`.
- **Phase 3 Report:** Committed and synchronized; final decision remains `CONDITIONAL GO`.
- **Preserved Working-Tree Files:** `M frontend/tsconfig.tsbuildinfo` and pre-existing untracked `docs/` files remain untouched.

---

## 4. Maintenance-Window Prerequisites

- **Local macOS vs Linux Host:** On this local macOS environment, `pipecraft-api.service`, `pipecraft-worker.service`, and `nginx` are **NOT APPLICABLE** (`0` running `uvicorn` / `backend.worker.runner` / `src.main` processes). For a future Linux host deployment, `nginx -t` and `systemd-analyze verify` remain **PENDING**.
- **PostgreSQL HBA & Roles:** `hba_file` is `/opt/homebrew/var/postgresql@16/pg_hba.conf` and operator role is `hariprasathc`. Exact production application login roles, client CIDRs, and runtime `local`/IPv4/IPv6 rejection tests remain **PENDING** Phase 4B.

---

## 5. Preflight SQL Validation (Read-Only Execution on `pipecraft`)

All 13 preflight queries from `DAT02_PHASE3_PRODUCTION_MIGRATION_PREPARATION.md` Section 5 executed cleanly (`psql -X -v ON_ERROR_STOP=1 -d pipecraft`) against the M03 schema:
- Queries **A–F** (active jobs, unclaimed queued jobs, terminal failed jobs, stale claims, active locks, in-flight uploads): **`0` rows each**.
- Queries **0–6** (non-operator sessions, active sessions, idle-in-transaction, long transactions `> 5s`, granted locks, ungranted locks, prepared transactions): **`0` rows each**.

---

## 6. Backup/Restore & Migration `04`/`05` Review

- **Backup/Restore Procedure (`Section 3`):** Verified `set -euo pipefail`, no-overwrite check on `$BACKUP_FILE`, fail-closed `RESTORE_DB_EXISTS` check, `pg_dump -Fc`, `pg_restore --list`, `pg_restore --exit-on-error`, and length-prefixed `row_to_json` MD5 `diff -u` parity across all 16 M03 tables.
- **Migrations `04` & `05`:** Both are transactional (`BEGIN; ... COMMIT;`) and idempotent (`IF NOT EXISTS`). Migration `04` must run before `05` (`05` references `platform.etl_jobs(job_id)` and `verify_schema_ready()` checks `04` first). Post-migration preservation excludes `platform.etl_jobs` full-row JSON comparison (M04 adds columns) and checks all 15 unchanged tables.

---

## 7. Phase 4A Go/No-Go Checklist

| Check | Status | Notes |
|---|---|---|
| `pipecraft` on Migration `03` only (`16` tables) | **PASS** | Verified read-only (`has_m04=f`, `has_m05=f`) |
| Phase 3 report committed & synced with `origin/main` | **PASS** | `5adc86f1277854ea52622e37b3c4ff3cdbcea2ee` |
| All 13 preflight SQL queries valid on M03 schema | **PASS** | Executed read-only on `pipecraft` (`0` rows each) |
| Backup/restore & 16-table parity script reviewed | **PASS** | `DAT02_PHASE3_PRODUCTION_MIGRATION_PREPARATION.md` |
| Linux `systemd` / `nginx` service shutdown | **NOT APPLICABLE** | Local macOS environment (`0` active processes) |
| HBA runtime rejection tests (`local`, IPv4, IPv6) | **PENDING** | Required PASS in Phase 4B |
| Operator connection test | **PENDING** | Required PASS in Phase 4B |
| Pre-backup non-operator session check (Query 0) | **PENDING** | Required PASS in Phase 4B |
| Fresh `pg_dump -Fc` backup & SHA-256 checksum | **PENDING** | Required PASS in Phase 4B |
| Disposable full restore (`pipecraft_dat02_prod_restore_check`) | **PENDING** | Required PASS in Phase 4B |
| All 16 M03 tables parity (`diff -u`) | **PENDING** | Required PASS in Phase 4B |
| Phase 4B explicit authorization | **PENDING** | Required before backup/restore operations |
| Phase 4B independent review | **PENDING** | Must be Accepted before Phase 4C |
| Phase 4C explicit production migration authorization | **PENDING** | Required separately before Migrations `04`/`05` |
| Migration `04` validation | **PENDING** | Required PASS before Migration `05` in Phase 4C |
| Migration `05` validation & `verify_schema_ready()` | **PENDING** | Required PASS before service restoration in Phase 4C |

---

## 8. Recommended Next Step (Two-Phase Authorization Boundary)

Request **separate explicit authorization for Phase 4B (Production Backup and Restore Validation) only**. Production migrations (`04` and `05`) are reserved for **Phase 4C** and require a separate explicit authorization after Phase 4B evidence is independently reviewed and accepted.

- **Phase 4B — Production Backup and Restore Validation (No DDL):** Confirm maintenance window, quiesce writers, apply/test HBA isolation (`local`, IPv4, IPv6, operator allow), verify `0` non-operator sessions, capture fresh `pg_dump -Fc` + SHA-256, restore into `pipecraft_dat02_prod_restore_check`, verify 16-table `diff -u` parity, and produce the Phase 4B report. **Strictly prohibited in Phase 4B:** applying Migration `04` or `05`, modifying `pipecraft` schema, or running rollback SQL.
- **Phase 4C — Production Migration Execution (Separate Authorization Required):** Confirm Phase 4B acceptance, re-verify backup checksum and connection isolation, apply Migration `04` + validate, apply Migration `05` + validate (`verify_schema_ready()` + 15-table business-data preservation), restore services, and produce the Phase 4C report.
