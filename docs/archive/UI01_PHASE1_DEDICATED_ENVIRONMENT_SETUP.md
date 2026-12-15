# PipeCraft — `UI-01` Phase 1: Dedicated PostgreSQL Environment Setup

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch:** `main`
**HEAD (pre-report):** `09dcc9c1f480c5c7382df601a5a2e552058709e2` *(Note: `86e9a1e` was HEAD prior to committing `UI01_PHASE0_E2E_READINESS_ASSESSMENT.md` as `09dcc9c`)*
**Target Database:** `pipecraft_ui01`
**Storage Root:** `/Users/hariprasathc/Projects/pipecraft/data/ui01_uploads`
**Final Decision:** **`READY — ISOLATED DATABASE AND STORAGE INITIALIZED`**

---

## 1. Database Creation & Migration Execution (`pipecraft_ui01`)

Confirmed `pipecraft_ui01` was absent while `pipecraft` and `pipecraft_test` existed. Created `pipecraft_ui01` via `createdb pipecraft_ui01`, verified `current_database() = 'pipecraft_ui01'`, and applied `01`–`05` sequentially with `psql -d pipecraft_ui01 -X -v ON_ERROR_STOP=1`:

1. `sql/ddl/01_create_schemas_and_tables.sql` — `OK`
2. `sql/ddl/02_phase4_safe_migrations.sql` — `OK`
3. `sql/ddl/03_platform_and_workspace_isolation.sql` — `OK`
4. `sql/ddl/04_worker_claim_ownership.sql` — `OK`
5. `sql/ddl/05_data_quality_persistence.sql` — `OK`

---

## 2. Post-Migration Verification (`pipecraft_ui01`, Read-Only)

- `current_database()`: `pipecraft_ui01`
- Schemas present: `metadata`, `platform`, `staging`, `warehouse` (4 schemas)
- Base tables: `18`
- Initial state: `users = 0`, `jobs = 0`
- `pipecraft` and `pipecraft_test` remained completely untouched.

---

## 3. Isolated Storage & Configuration Verification

- Created `/Users/hariprasathc/Projects/pipecraft/data/ui01_uploads`.
- Verified `DB_NAME=pipecraft_ui01 LOCAL_STORAGE_DIR=data/ui01_uploads` resolves `get_engine(use_test_db=False).url.database = pipecraft_ui01` and `get_backend_settings().local_storage_dir = /Users/hariprasathc/Projects/pipecraft/data/ui01_uploads` without modifying `.env`.
