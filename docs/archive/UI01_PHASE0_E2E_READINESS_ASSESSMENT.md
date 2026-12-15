# PipeCraft — `UI-01` Phase 0: Isolated Environment & Full-Stack E2E Readiness Assessment

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch:** `main`
**HEAD / `origin/main`:** `86e9a1ef36bf4e6493ea6c7a1233078540328e46` (synchronized)
**Mode:** **STRICTLY READ-ONLY ASSESSMENT — NO DB, CONFIG, OR SERVICE CHANGES**
**Decision:** **`READY FOR UI-01 PHASE 1 EXECUTION`** *(Pending explicit user authorization.)*

---

## 1. Database & Worker Isolation Gate

- **Database Inventory (`postgres`, read-only):** `pipecraft` and `pipecraft_test` exist; `pipecraft_ui01` does not exist yet.
- **Configuration Override Verification:** Running with `DB_NAME=pipecraft_ui01 LOCAL_STORAGE_DIR=data/ui01_uploads` resolves `get_engine(use_test_db=False).url.database` to `pipecraft_ui01` and `get_backend_settings().local_storage_dir` to `/Users/hariprasathc/Projects/pipecraft/data/ui01_uploads` without modifying `.env`.
- **Gate Conclusions:**
  1. Primary DB protection (`pipecraft`): **PASS**
  2. Existing test DB protection (`pipecraft_test`): **PASS**
  3. Dedicated UI-01 DB feasibility (`pipecraft_ui01`): **PASS**
  4. API/worker DB target consistency: **PASS**
  5. Worker queue isolation: **PASS**

---

## 2. Frontend-to-Backend Workflow Compatibility

- **API Base URL (`frontend/src/api/client.ts:27`):** Defaults to `http://localhost:8000/api/v1` (overridable via `VITE_API_BASE_URL`).
- **CORS (`get_backend_settings().cors_origins`):** `('http://localhost:5173', 'http://127.0.0.1:5173')` — matches Vite dev server.
- **Supported UI Flows:**
  1. Registration & Login (`RegisterPage.tsx`, `LoginPage.tsx` -> `/api/v1/auth/register`, `/api/v1/auth/login`, JWT stored in auth context).
  2. Project Creation & Navigation (`ProjectsPage.tsx` -> `/api/v1/projects`).
  3. CSV Upload, Inspection, Mapping & Job Submission (`ProjectDetailPage.tsx` -> `/datasets/upload-url`, `PUT .../upload/{token}`, `/datasets/confirm`, `/datasets/{id}/mapping`, `/jobs`).
  4. Job Status Polling, Warehouse Explorer, Data Quality & Analytics (`ProjectDetailPage.tsx`, `DashboardPage.tsx` -> `/jobs`, `/warehouse/*`, `/quality/*`, `/analytics/*`).

---

## 3. Minimal Canonical Fixtures (for Phase 1)

- `customers.csv`: `customer_id,full_name,email,city,country,segment,signup_date` (`CUST-1,Aarav,aarav@example.com,Pune,India,Retail,2024-05-01`)
- `products.csv`: `product_id,title,unit_price,stock,category` (`1,Starter Widget,10.0,10,General`)
- `orders.csv`: `order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price,discount_amount,order_status,updated_at` (`ORD-1,1,CUST-1,1,2026-01-15,1,10.0,0.0,completed,2026-01-15T10:00:00+00:00`)

---

## 4. Proposed Phase 1 Execution Plan (Pending Authorization)

1. **Create & Migrate `pipecraft_ui01`:** `createdb pipecraft_ui01`, then apply `sql/ddl/01` through `05` to `pipecraft_ui01` only.
2. **Start API (port `8000`):**
   ```bash
   DB_NAME=pipecraft_ui01 LOCAL_STORAGE_DIR=data/ui01_uploads .venv/bin/python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
   ```
3. **Start Worker:**
   ```bash
   DB_NAME=pipecraft_ui01 LOCAL_STORAGE_DIR=data/ui01_uploads .venv/bin/python -m backend.worker.runner --poll-interval 2.0
   ```
4. **Start Frontend (port `5173`):** `cd frontend && npm run dev`
5. **Execute UI Walkthrough:** Register -> Create Project -> Upload & Map `customers`, `products`, `orders` -> Run `full` ETL -> Verify Job, Warehouse Explorer, Data Quality, and Analytics -> Stop services cleanly.
