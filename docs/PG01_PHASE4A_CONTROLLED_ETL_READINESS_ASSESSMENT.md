# PipeCraft — `PG-01` Phase 4A: Controlled ETL Test Readiness Assessment

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch:** `main`
**HEAD:** `4ca2ddd419b5c72badcafbc760e0e846e2f82e7c`
**Target Database:** `pipecraft` (not `pipecraft_test`)
**Mode:** **READ-ONLY ASSESSMENT — NO USER, PROJECT, DATASET, UPLOAD, OR JOB CREATED**
**Decision:** **`READY FOR CONTROLLED SINGLE-JOB ETL VERIFICATION`** *(Pending explicit user authorization.)*

---

## 1. Current Primary Database Baseline (`pipecraft`, Read-Only)

Executed inside `BEGIN TRANSACTION READ ONLY;`:

- `platform.users`: `0`
- `platform.workspaces`: `1`
- `platform.projects`: `1`
- `platform.datasets`: `0`
- `platform.etl_jobs`: `0`
- `platform.project_execution_locks`: `0`

---

## 2. Authentication & Test-User Readiness

- **Registration & Login:** `POST /api/v1/auth/register` (`backend/app/routers/auth.py:40`) accepts `RegisterRequest` (`email`, `password`, `full_name`, `workspace_name`), calls `repo.create_user_and_workspace()`, hashes passwords with `hash_password()`, and returns `AuthResponse` with a signed JWT (`create_access_token()`). `POST /api/v1/auth/login` (`auth.py:63`) verifies credentials and issues a JWT.
- **Workspace Isolation:** Registration automatically creates a new isolated workspace owned by the registered user.
- **Existing Workspace/Project:** The existing `(workspace_id=1, project_id=1)` CLI default has `0` users; registering a new user creates a separate workspace (`workspace_id > 1`) and leaves existing `(1, 1)` data untouched.
- **Bootstrap:** No separate dev-only token-bypass bootstrap is needed or recommended; standard `POST /api/v1/auth/register` + `POST /api/v1/projects` is the safest, security-compliant path.

---

## 3. ETL Job Creation & Execution Path

1. **Project Creation:** `POST /api/v1/projects` (`backend/app/routers/projects.py:59`) creates a workspace-scoped project.
2. **Upload URL Request:** `POST /api/v1/projects/{project_id}/datasets/upload-url` (`backend/app/routers/datasets.py:70`) validates `.csv` extension and `max_upload_size_bytes`, generating `upload_token` and `storage_key`.
3. **File Upload:** `PUT /api/v1/projects/{project_id}/datasets/upload/{upload_token}` (`datasets.py:120`) reserves the pending upload, streams bounded 64 KB chunks to `StorageBackend` (`LocalStorageBackend` when `STORAGE_BACKEND=local`), and marks the upload received.
4. **Dataset Confirmation & Mapping:** `POST /api/v1/projects/{project_id}/datasets` (`datasets.py:193`) registers the dataset; `POST /api/v1/projects/{project_id}/datasets/{dataset_id}/mapping` (`datasets.py:330`) marks it `mapped`.
5. **Job Submission:** `POST /api/v1/projects/{project_id}/jobs` (`backend/app/routers/jobs.py:76`) runs `_validate_project_datasets_ready()` (requiring mapped `customers` and `orders` datasets; `products` optional) and calls `repo.create_job()` (`ActiveJobExistsError` -> HTTP `409`).
6. **Worker Claim & Execution (`backend/worker/runner.py`):** `ETLWorker.run_once()` calls `recover_stale_jobs()`, `claim_next_job()` (`FOR UPDATE OF j SKIP LOCKED`, `claim_token`, `claim_generation`), and `process_job()`, which stages storage objects into a temporary directory, acquires a fenced project execution lock, runs `execute_etl_batch()`, persists warehouse (`warehouse.dim_customers`, `warehouse.dim_products`, `warehouse.fact_sales`) and data-quality (`platform.etl_data_quality_results`, `platform.etl_rejected_records`) records, updates `platform.etl_jobs` to `completed` (or `failed`/`requeued`), and releases the project execution lock.

---

## 4. Test Fixture & Isolation Strategy

- **Isolation:** Register a dedicated test user (creating a new workspace) and a dedicated test project (e.g., `pg01-phase4-smoke`), keeping `(workspace_id=1, project_id=1)` completely untouched.
- **Minimum Realistic Dataset:**
  - `customers.csv` (1+ valid row): `customer_id,full_name,email,city,country,segment,signup_date` (e.g., `CUST-1,Aarav,aarav@example.com,Pune,India,Retail,2024-05-01`).
  - `orders.csv` (1+ valid row): `order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price,discount_amount,order_status,updated_at` (e.g., `ORD-1,1,CUST-1,1,2026-01-15,1,10.0,0.0,completed,2026-01-15T10:00:00+00:00`).
  - Optional invalid row: Can be included in a second test or as a malformed row in `orders.csv` (e.g., negative quantity) to exercise `platform.etl_rejected_records` without failing the batch.

---

## 5. Worker Execution & Verification Plan

1. Start API temporarily or use `TestClient`? Use a controlled local FastAPI instance (`uvicorn backend.app.main:app --host 127.0.0.1 --port 8000`) to register the test user, create the isolated project, upload & map `customers.csv` and `orders.csv`, and submit one `full` ETL job (`POST /api/v1/projects/{project_id}/jobs`).
2. Execute **exactly one** worker invocation:
   ```bash
   .venv/bin/python -m backend.worker.runner --once
   ```
3. Verify via API (`GET /api/v1/projects/{project_id}/jobs/{job_id}`) and read-only SQL (`BEGIN TRANSACTION READ ONLY; ... ROLLBACK;`):
   - `platform.etl_jobs`: `status = 'completed'`, `records_processed >= 2`, `records_accepted >= 2`, `run_id IS NOT NULL`.
   - `platform.project_execution_locks`: `0` rows remaining.
   - `warehouse.dim_customers` / `warehouse.fact_sales`: expected rows scoped to `(workspace_id, project_id)`.
   - `platform.etl_data_quality_results`: persisted quality metrics for the run.

---

## 6. Cleanup & Recovery Assessment

- **Soft Delete:** `DELETE /api/v1/projects/{project_id}` (`projects.py:88`) calls `repo.soft_delete_project()`, which hides the project from API queries without hard-deleting historical warehouse/job/quality rows.
- **Recommendation:** Retain the isolated test project (or soft-delete it via API) rather than issuing manual SQL `DELETE` statements against `pipecraft`.
- **Mid-Run Failure Recovery:** If the worker fails midway, `claim_next_job()` / `recover_stale_jobs()` and fenced lease expiration release the lock and either requeue (up to `max_attempts`) or mark the job `failed` with `error_message` preserved.

---

## 7. Risks & Blockers

- **P0:** None.
- **P1:** None.
- **P2 (`4G4-01`):** `build_worker_config()` couples worker startup to `JWT_SECRET_KEY` (already satisfied in `.env`).
- **P2 (Test Artifacts):** Retaining a dedicated test workspace/project in `pipecraft` is safer than manual SQL cleanup; soft-delete via API is available if hiding it from UI/API listings is desired.
