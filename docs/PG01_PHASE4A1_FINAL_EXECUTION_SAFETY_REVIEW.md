# PipeCraft — `PG-01` Phase 4A.1: Final Execution Safety Review

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch:** `main`
**HEAD:** `3b43154924c0cfb332afd38907a8639bb3c0c72c`
**Target Database:** `pipecraft` (not `pipecraft_test`)
**Mode:** **READ-ONLY REVIEW — NO WORKFLOW OR WORKER EXECUTED**
**Decision:** **`APPROVED FOR CONTROLLED SINGLE-JOB ETL EXECUTION`** *(Pending explicit user authorization.)*

---

## 1. Product Dataset & Referential Integrity

- **Schema Constraint (`warehouse.fact_sales`):**
  - `fk_fact_sales_ws_proj_product`: `FOREIGN KEY (workspace_id, project_id, product_key) REFERENCES warehouse.dim_products(workspace_id, project_id, product_key) MATCH FULL`
  - `fk_fact_sales_ws_proj_customer`: `FOREIGN KEY (workspace_id, project_id, customer_key) REFERENCES warehouse.dim_customers(workspace_id, project_id, customer_key) MATCH FULL`
- **ETL Loader Behavior (`src/load/warehouse_loader.py:261`):** `fact_sales` loading looks up `product_key` from `warehouse.dim_products` scoped to `(workspace_id, project_id, product_id)`.
- **Finding:** Although the API (`_validate_project_datasets_ready` in `backend/app/routers/jobs.py:55-69`) only requires `customers` and `orders` to be mapped and treats `products` as optional, **a `products` dataset MUST be uploaded and mapped for a new isolated project** so `warehouse.dim_products` contains `product_id=1` before `fact_sales` inserts. Otherwise, `orders.csv` rows referencing `product_id=1` cannot resolve a `product_key` in `dim_products`.

---

## 2. Exact Dataset Mapping Payloads

- **Endpoint:** `POST /api/v1/projects/{project_id}/datasets/{dataset_id}/mapping` (`backend/app/routers/datasets.py:330`)
- **Request Schema (`ColumnMappingRequest`):** `{"mapping": { "<source_csv_col>": "<target_canonical_col>", ... }}` (source-to-target dictionary).
- **Status Transition:** `validate_column_mapping()` checks required fields; when `missing_required` is empty, dataset status transitions to `"mapped"` (`datasets.py:353`).
- **Exact Identity Mappings for Minimal CSVs:**
  - `customers`: `{"mapping": {"customer_id": "customer_id", "full_name": "full_name", "email": "email", "city": "city", "country": "country", "segment": "segment", "signup_date": "signup_date"}}`
  - `products`: `{"mapping": {"product_id": "product_id", "product_name": "product_name", "category": "category", "price": "price"}}`
  - `orders`: `{"mapping": {"order_id": "order_id", "order_item_id": "order_item_id", "customer_id": "customer_id", "product_id": "product_id", "order_date": "order_date", "quantity": "quantity", "unit_price": "unit_price", "discount_amount": "discount_amount", "order_status": "order_status", "updated_at": "updated_at"}}`

---

## 3. Effective Storage Backend & Upload Destination

- **Effective Configuration (`get_backend_settings()`):**
  - `storage_backend = local` (`LocalStorageBackend`)
  - `local_storage_dir = /Users/hariprasathc/Projects/pipecraft/data/uploads`
- **Persistence & Staging:** Upload tokens and `storage_key`s are persisted in PostgreSQL (`platform.datasets`). The worker reads from the same `StorageBackend` (`LocalStorageBackend`), copies inputs into a per-job `TemporaryDirectory`, and cleans up the temporary directory on exit. Uploaded source CSVs remain under `data/uploads/workspaces/{workspace_id}/projects/{project_id}/...` after processing.

---

## 4. Worker Queue Isolation & Single-Job Guarantee

- **Global Queue (`backend/worker/runner.py:140-152`):** `claim_next_job()` selects from a global queue (`WHERE j.status = 'queued' ... ORDER BY j.created_at ASC, j.job_id ASC FOR UPDATE OF j SKIP LOCKED`).
- **Single-Job Guarantee:** `ETLWorker.run_once()` claims at most **one** job and exits. Because `pipecraft` currently has `0` jobs and `0` active PipeCraft processes, submitting one job in an isolated workspace/project and running `.venv/bin/python -m backend.worker.runner --once` guarantees only that job is eligible and claimed.

---

## 5. Final Test Design (Pending Authorization)

1. **Minimal Fixtures:**
   - `customers.csv`: `CUST-1,Aarav,aarav@example.com,Pune,India,Retail,2024-05-01`
   - `products.csv`: `1,Starter Widget,General,10.0`
   - `orders.csv`: `ORD-1,1,CUST-1,1,2026-01-15,1,10.0,0.0,completed,2026-01-15T10:00:00+00:00`
2. **API Sequence:** `POST /api/v1/auth/register` -> `POST /api/v1/projects` -> upload & map `customers`, `products`, and `orders` -> `POST /api/v1/projects/{project_id}/jobs` (`{"execution_mode": "full"}`).
3. **Worker Execution:** `.venv/bin/python -m backend.worker.runner --once` (expect exit code `0`).
4. **Verification:** Read-only SQL on `platform.etl_jobs` (`status='completed'`), `platform.project_execution_locks` (`0` rows), `warehouse.dim_customers`, `warehouse.dim_products`, `warehouse.fact_sales`, and `platform.etl_data_quality_results`.
5. **Cleanup:** Retain the isolated test project or soft-delete via `DELETE /api/v1/projects/{project_id}`.
