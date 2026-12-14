# PipeCraft — `PG-01` Phase 4B.1: Post-Execution Evidence Audit

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch:** `main`
**HEAD (pre-report):** `b4680403ff7d6066a4fbb5f4053d185159212ea7`
**Target Database:** `pipecraft` (`ws=2`, `proj=2`, `job_id=2`, `run_id=9`)
**Mode:** **STRICTLY READ-ONLY AUDIT**
**Final Decision:** **`CONFIRMED WITH NON-BLOCKING ARTIFACTS`**

---

## 1. Audit of `dataset_id = 2`

Read-only inspection of `platform.datasets`:

- `dataset_id = 1`: `(ws=2, proj=2)`, `customers`, `status = mapped`, `storage_key = workspaces/2/projects/2/datasets/d95e2c533e4f482a9b47aad71a9d9d04.csv`
- `dataset_id = 2`: `(ws=2, proj=2)`, `products`, `status = uploaded`, `storage_key = workspaces/2/projects/2/datasets/1d7aece229214bec959d580de2bf4992.csv`
- `dataset_id = 3`: `(ws=2, proj=2)`, `products`, `status = mapped`, `storage_key = workspaces/2/projects/2/datasets/94b5565d806e4052a3d4118ae345bf89.csv`
- `dataset_id = 4`: `(ws=2, proj=2)`, `orders`, `status = mapped`, `storage_key = workspaces/2/projects/2/datasets/de335b0983444085acf78d114fc4992b.csv`

**Finding:** `dataset_id = 2` is an unmapped `products` upload artifact from the earlier API attempt before adjusting `products.csv` to canonical headers (`product_id,title,unit_price,stock,category`). It was not used by `job_id = 2` / `run_id = 9` (which used `dataset_id = 3`). It is non-blocking and left untouched.

---

## 2. Data-Quality Persistence Verification

Actual tables in `pipecraft`: `platform.etl_run_source_quality` and `platform.etl_rejected_records`.

- `platform.etl_run_source_quality` (`ws=2, proj=2, run_id=9, job_id=2`): **3 rows**
  - `customers`: `input_count=1, valid_count=1, rejected_count=0, rejection_summary_json={}`
  - `orders`: `input_count=1, valid_count=1, rejected_count=0, rejection_summary_json={}`
  - `products`: `input_count=1, valid_count=1, rejected_count=0, rejection_summary_json={}`
- `platform.etl_rejected_records` (`ws=2, proj=2, run_id=9`): **0 rows** (consistent with `rejected_count=0`).

---

## 3. Reconciliation of Earlier Verification Exit Code `1`

The Phase 4B post-execution SQL command exited with code `1` because it queried `platform.etl_data_quality_results` (a non-existent table name) instead of `platform.etl_run_source_quality`. This was an exploratory SQL table-name error, not an application or data-integrity failure.

---

## 4. Independent End-to-End Verification (`pipecraft`, Read-Only)

- `platform.etl_jobs`: `job_id = 2`, `ws = 2`, `proj = 2`, `run_id = 9`, `status = completed`, `records_processed = 3`, `records_accepted = 3`, `records_rejected = 0` (sole job in `platform.etl_jobs`).
- `platform.project_execution_locks`: `0` remaining locks.
- `warehouse.fact_sales` joined to `dim_customers` and `dim_products` (`ws=2, proj=2`): `order_id = ORD-1`, `customer_key = 33` (`CUST-1`), `product_key = 202` (`product_id = 1`), `quantity = 1`, `net_amount = 10.00`.
- Original project `(ws=1, proj=1)`: `0` jobs, `0` datasets (unchanged).

---

## 5. Git & Safety Verification

- All pre-existing modified/untracked files were preserved; `.env` remains Git-ignored; no records were modified or deleted.
