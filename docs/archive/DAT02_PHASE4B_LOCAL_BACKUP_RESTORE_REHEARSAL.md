# PipeCraft — `DAT-02` Phase 4B: Local Backup, Restore & Data Integrity Validation

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `e9e062c6b3f7a37bcd8210acd0b71487f40a83e1`
**Final Decision:** **`PASS`** *(Local backup, disposable restore, and 16-table parity validation succeeded with zero discrepancies; Migrations `04` and `05` were NOT executed.)*

---

## 1. Objective & Scope

Prove that `pipecraft` (Migration `03` only) can be cleanly backed up with `pg_dump -Fc`, restored into an isolated disposable database (`pipecraft_dat02_prod_restore_check`), and verified for 100% 16-table schema, row-count, and canonical row-checksum parity without modifying `pipecraft` or applying Migrations `04` or `05`.

---

## 2. Environment & Initial Git State

- **Environment:** macOS (`aarch64-apple-darwin25.6.0`), PostgreSQL `16.15 (Homebrew)`.
- **Initial Git:** `main` at `e9e062c6b3f7a37bcd8210acd0b71487f40a83e1`, equal to `origin/main`; pre-existing `M frontend/tsconfig.tsbuildinfo` and untracked `docs/` files preserved.

---

## 3. Initial Primary Database & Writer Preflight (`2026-12-14 16:05:49+05:30`)

- **OS Processes:** `NO_ACTIVE_PIPECRAFT_PROCESSES` (`uvicorn`, `backend.worker.runner`, `src.main`).
- **Database States:** `pipecraft|16|f|f`, `pipecraft_test|18|t|t`, `pipecraft_dat02_rehearsal|18|t|t`.
- **Preflight SQL (Queries A–F & 0–6 on `pipecraft`):** All `13` checks returned **`0`**.

---

## 4. Backup & Archive Verification

- **Backup File:** `/Users/hariprasathc/pipecraft_backups/dat02_rehearsal/pipecraft_phase4b_20261214_160603.dump`
- **Size:** `77K`
- **SHA-256:** `8b40d6bc54ab585fd6582c808f01573a41917b02a0a694c6166815dfe96ee818`
- **`pg_restore --list`:** Exited `0` (`140` lines).

---

## 5. Disposable Restore & `diff -u` 16-Table Parity

- Verified `pipecraft_dat02_prod_restore_check` did not exist (`SELECT EXISTS (...)` -> `f`), created it, and restored with `pg_restore --no-owner --no-privileges --exit-on-error` (exit `0`).
- Executed identical `PARITY_SQL` against `pipecraft` (`phase4b_source_parity_20261214_160603.txt`) and `pipecraft_dat02_prod_restore_check` (`phase4b_restore_parity_20261214_160603.txt`).
- **`diff -u` Result:** **Exit `0` (zero differences)** across all `16` M03 base tables:

| Table | Row Count | Canonical Length-Prefixed `row_to_json` MD5 |
|---|---:|---|
| `metadata.etl_pipeline_runs` | `8` | `f0d35f892a8512ea9a3d0a0b09b09163` |
| `metadata.etl_watermarks` | `3` | `fb7be40c89c188dbd29a5e656a8dbf51` |
| `platform.audit_logs` | `0` | `EMPTY` |
| `platform.datasets` | `0` | `EMPTY` |
| `platform.etl_jobs` | `0` | `EMPTY` |
| `platform.pending_uploads` | `0` | `EMPTY` |
| `platform.project_execution_locks` | `0` | `EMPTY` |
| `platform.projects` | `1` | `1fc3f1e3310e8331a1d4b9882639a928` |
| `platform.users` | `0` | `EMPTY` |
| `platform.workspaces` | `1` | `2d10bd3657ea22aec2066dae6c5a5cd8` |
| `staging.stg_customers` | `25` | `0f9af8a7ca85a5145f15d6d29faf5cb2` |
| `staging.stg_orders` | `50` | `5e2930fd097d92ede6c891ebc7ce72f3` |
| `staging.stg_products` | `194` | `7ff17564e0b2678fc910c8d57a3bd671` |
| `warehouse.dim_customers` | `25` | `f6c4e9e043697f117c7101073b959049` |
| `warehouse.dim_products` | `194` | `9e2933d10439ee6a9cfeae6601b6cf4e` |
| `warehouse.fact_sales` | `50` | `6e2ebdb53730fd8b780ec71991d8d04a` |

---

## 6. Read-Only Restore Validation & Deviations

- `pipecraft_dat02_prod_restore_check`: `5` schemas, `16` base tables, `has_m04=f`, `has_m05=f`, `30` indexes, `19` foreign keys.
- **Issues / Deviations:** None.

---

## 7. Explicit Non-Execution Statement

**Migrations `04` and `05` were NOT executed.** `pipecraft` remains unchanged on Migration `03` (`pipecraft|16|f|f`), and Phase 4C requires separate explicit authorization.
