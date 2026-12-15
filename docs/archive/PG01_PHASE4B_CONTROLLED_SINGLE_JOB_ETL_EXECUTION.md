# PipeCraft — `PG-01` Phase 4B: Controlled Single-Job ETL Execution

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch:** `main`
**HEAD (pre-report):** `e8f71c08a27938532832d12adcf2b3b86910ddac`
**Target Database:** `pipecraft` (not `pipecraft_test`)
**Final Decision:** **`PASS — END-TO-END POSTGRESQL ETL VERIFIED`**

---

## 1. Initial Preflight & Database Baseline

- `PLATFORM_PERSISTENCE=postgres`, `DB_NAME=pipecraft`, `STORAGE_BACKEND=local` (`/Users/hariprasathc/Projects/pipecraft/data/uploads`).
- `.env` remained Git-ignored (`.gitignore:6:.env`).
- `NO_ACTIVE_PIPECRAFT_PROCESSES`; port `8000` free.
- Baseline (`pipecraft`, read-only): `0` jobs, `0` execution locks, default project `(workspace_id=1, project_id=1)` present (`Local CLI Default Project`).

---

## 2. Isolated Test Identity, Project & Fixtures

- **Test User:** `user_id = 1` (`pg01-phase4b-45fb552e@example.com`, no credentials stored/printed)
- **Workspace:** `workspace_id = 2` (`PG01 Controlled ETL Test`)
- **Project:** `project_id = 2` (`pg01-controlled-etl-test`)
- **Datasets Uploaded, Confirmed & Mapped:**
  - `customers` (`dataset_id = 1`, `status = mapped`)
  - `products` (`dataset_id = 3`, `status = mapped`; note: `products.csv` used canonical headers `product_id,title,unit_price,stock,category` per `csv_inspector.py`)
  - `orders` (`dataset_id = 4`, `status = mapped`)
- **Job Submitted:** `job_id = 2`, `execution_mode = full`, initial `status = queued`.

---

## 3. Worker Execution

After stopping the temporary `uvicorn` process and confirming `NO_ACTIVE_PIPECRAFT_PROCESSES` with `job_id = 2` as the sole queued job and `0` locks:

```bash
.venv/bin/python -m backend.worker.runner --once
```

- **Exit Code:** `0`
- **Outcome:** Claimed `job_id = 2`, acquired fenced project lease (`fencing_token = 1`), executed `run_id = 9` (`status = success`, `extracted = 3`, `loaded = 3`, `rejected = 0`), released project lease, and completed `job_id = 2`.

---

## 4. Post-Execution Verification (`pipecraft`, Read-Only)

- **Job Lifecycle (`platform.etl_jobs`):** `job_id = 2`, `workspace_id = 2`, `project_id = 2`, `run_id = 9`, `status = completed`, `records_processed = 3`, `records_accepted = 3`, `records_rejected = 0`, `attempt_count = 1`, `claim_generation = 1`.
- **Execution Locks (`platform.project_execution_locks`):** `0` remaining locks.
- **Warehouse (`ws=2, proj=2`):**
  - `warehouse.dim_customers`: `customer_key = 33`, `customer_id = CUST-1`, `full_name = Aarav`
  - `warehouse.dim_products`: `product_key = 202`, `product_id = 1`, `title = Starter Widget`
  - `warehouse.fact_sales`: `order_id = ORD-1`, `customer_key = 33`, `product_key = 202`, `quantity = 1`, `net_amount = 10.00`
- **Storage:** Uploaded CSVs persisted under `data/uploads/workspaces/2/projects/2/datasets/`.
- **Original Project Isolation (`ws=1, proj=1`):** `0` jobs, `0` datasets (unchanged).

---

## 5. Cleanup & Git Synchronization

- No test records were deleted; the isolated workspace/project and its artifacts are retained for inspection.
- All pre-existing modified/untracked files were preserved.
