# PipeCraft 2.0 — Phase 4C: Data Quality Persistence, APIs & UI

**Status:** Implemented and verified against `pipecraft_test`.
**Important:** Production `PLATFORM_PERSISTENCE` in `.env` remains `memory`; migration `05` has **not** been applied to production `pipecraft`.

---

## 1. Architecture & Implementation Decisions

- **Additive PostgreSQL Persistence (`src/load/quality_loader.py`):**
  - Persists per-source quality metrics (`input_count`, `valid_count`, `rejected_count`, `rejection_summary_json`, `quarantine_storage_key`) and rejected row payloads (`raw_record_json`, `rejection_reasons_json`, `row_number`) idempotently via `ON CONFLICT DO UPDATE`.
  - Enabled by `ETLExecutionRequest.persist_quality_details=True` (set by `backend/worker/runner.py`). CLI runs default to `False` so `pipecraft` (without migration `05`) remains 100% compatible.
  - Persists quality details inside TX 2 for successful runs **and** inside TX 3 for runs that fail after `run_transformations()`.
- **Source Row Identity (`row_number`):**
  - Transformers (`product_transformer.py`, `customer_transformer.py`, `order_transformer.py`) preserve the 1-based source data-record ordinal (`source_row_number`, excluding CSV header; same 1-based ordinal for API products) via `build_rejected_dataframe()` before resetting DataFrame indexes.
  - `platform.etl_rejected_records.row_number`, the `/rejected` API response, downloaded quarantine CSVs (`row_number` column), and the Data Quality UI all use this identical 1-based source ordinal, while `raw_record_json` excludes internal tracking fields (`source_row_number`, `rejection_reasons`).
- **Quarantine Artifact Upload & Recovery:**
  - Non-empty quarantine CSV artifacts are uploaded via `StorageBackend` *before* PostgreSQL TX 2 (or failure TX 3) completes, and their storage keys (`quarantine_storage_key`) are persisted during TX 2 or TX 3.
  - Because PostgreSQL and object storage do not share an atomic distributed transaction, an interrupted persistence transaction after `put_bytes()` can leave orphaned objects in storage.
  - A future reconciliation/cleanup mechanism (comparing object-storage keys under `workspaces/.../quarantine/` against committed `platform.etl_run_source_quality.quarantine_storage_key` rows) is required before production S3 deployment.
- **JSONB NaN Sanitization:**
  - `create_dataset()` in `SqlAlchemyPlatformRepository` sanitizes non-finite float values (`NaN`/`Infinity`) to `None` in `sample_records_json` so CSVs with missing values persist cleanly to PostgreSQL `JSONB`.

---

## 2. Database Schema & Migration Details

- **Forward Migration:** `sql/ddl/05_data_quality_persistence.sql` (applied to `pipecraft_test` only):
  - `platform.etl_run_source_quality` (`uq_quality_ws_proj_run_source`, `fk_quality_project`, `fk_quality_run_same_project`, `idx_quality_ws_proj_run`)
  - `platform.etl_rejected_records` (`uq_rejected_ws_proj_run_source_row`, `fk_rejected_project`, `fk_rejected_run_same_project`, `idx_rejected_ws_proj_run_source`)
- **Rollback Migration:** `sql/ddl/05_rollback_data_quality_persistence.sql`:
  - Drops indexes and `etl_rejected_records` / `etl_run_source_quality` with `RESTRICT` inside a transaction.

---

## 3. API Endpoints

All mounted under `/api/v1/projects/{project_id}/quality/...` and protected by `Depends(require_project_access)`:
1. `GET /api/v1/projects/{project_id}/quality/runs` — List recent ETL runs with per-source quality summaries (`limit <= 50`).
2. `GET /api/v1/projects/{project_id}/quality/runs/{run_id}` — Retrieve quality overview for a single run.
3. `GET /api/v1/projects/{project_id}/quality/runs/{run_id}/rejected` — Paginated rejected records (`source_name` filter, `page`, `page_size <= 100`).
4. `GET /api/v1/projects/{project_id}/quality/runs/{run_id}/download?source_name=...` — Authenticated CSV download from `StorageBackend` using the DB-persisted `quarantine_storage_key`.

In `memory` mode, endpoints raise `QualityUnavailableError` -> HTTP `503` (`code: "QUALITY_UNAVAILABLE"`).

---

## 4. Frontend Functionality

- Created `frontend/src/components/quality/DataQualityPanel.tsx` and wired it into `frontend/src/pages/ProjectDetailPage.tsx` (`Data Quality` tab).
- Added typed contracts in `frontend/src/types/api.ts` and `qualityApi` (including authenticated Blob CSV download) in `frontend/src/api/client.ts`.
- Displays run selector, summary `StatCard`s (`Extracted Records`, `Accepted Records` = sum of per-source `valid_count`, `Rejected Records`, `Warehouse Rows Upserted` = `records_loaded`, and `Run Status`), per-source quality cards with reason breakdowns and CSV download button, source filter, paginated rejected-record table, and loading/empty/`QUALITY_UNAVAILABLE`/retryable error states.

---

## 5. Verification Results

- **Python Pytest Suite (`.venv/bin/pytest`)**: **64 passed, 1 warning in 5.81s** (including 3 new integration tests in `tests/test_data_quality.py` covering `503 QUALITY_UNAVAILABLE`, auth, worker quality/artifact persistence, authenticated CSV download, `404` on missing artifacts, cross-workspace & cross-project isolation, failed-run partial persistence, and idempotent upserts).
- **Frontend (`frontend/`)**: `npm run build` (`1.88s`), `npm run lint` (`0` errors), `npm test` (**12 passed** across 4 test files, including 3 tests in `DataQualityPanel.test.tsx`).
- **CLI Incremental Regression (`pipecraft_test`)**: `DB_NAME=pipecraft_test .venv/bin/python -m src.main run --mode incremental` completed `run_id=1` (`status=success`).
- **Production `pipecraft` DB**: Untouched (`prod_runs=8`, `prod_max_run=8`, `etl_run_source_quality` absent).

---

## 6. Known Limitations

- Data Quality inspection requires `PLATFORM_PERSISTENCE=postgres`; `memory` mode returns `503 QUALITY_UNAVAILABLE`.
- Analytics Dashboard (`Phase 4D`) remains to be implemented.
