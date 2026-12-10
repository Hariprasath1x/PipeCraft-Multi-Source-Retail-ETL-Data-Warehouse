# PipeCraft 2.0 — Phase 4B: Warehouse Explorer

**Status:** Implemented and verified against `pipecraft_test`.
**Important:** Production `PLATFORM_PERSISTENCE` in `.env` remains `memory`; production `pipecraft` has **not** been modified.

---

## 1. Architecture Summary

Phase 4B exposes project-scoped, read-only exploration of the PostgreSQL star schema (`warehouse.dim_products`, `warehouse.dim_customers`, `warehouse.fact_sales`) through authenticated FastAPI endpoints and a React `WarehouseExplorerPanel` integrated into `ProjectDetailPage.tsx`.

- **No schema changes required:** Reuses the existing `03_platform_and_workspace_isolation.sql` composite keys and indexes.
- **PostgreSQL requirement:** `InMemoryPlatformRepository` raises `WarehouseUnavailableError`, mapped by the warehouse router to HTTP `503 Service Unavailable` with error code `WAREHOUSE_UNAVAILABLE`.

---

## 2. API Endpoints

All endpoints are mounted under `/api/v1/projects/{project_id}/warehouse/...` and protected by `Depends(require_project_access)`:

1. `GET /api/v1/projects/{project_id}/warehouse/products`
   - Query params: `page (>= 1)`, `page_size (1..100, default 25)`, `search` (title/SKU/brand `ILIKE`), `category`, `sort_by` (`product_id`, `title`, `unit_price`, `stock`, `updated_at`), `sort_dir` (`asc`, `desc`).
2. `GET /api/v1/projects/{project_id}/warehouse/customers`
   - Query params: `page (>= 1)`, `page_size (1..100, default 25)`, `search` (full_name/email/customer_id `ILIKE`), `segment`, `country`, `sort_by` (`customer_id`, `full_name`, `signup_date`, `updated_at`), `sort_dir` (`asc`, `desc`).
3. `GET /api/v1/projects/{project_id}/warehouse/sales`
   - Query params: `page (>= 1)`, `page_size (1..100, default 25)`, `order_id`, `order_status`, `date_from`, `date_to` (validated `date_from <= date_to`), `sort_by` (`order_date`, `net_amount`, `quantity`, `order_id`), `sort_dir` (`asc`, `desc`).

Response envelope:
```json
{
  "items": [],
  "total": 0,
  "page": 1,
  "page_size": 25,
  "total_pages": 0
}
```

---

## 3. Pagination, Sorting & Isolation Strategy

- **Database-level pagination & counting:** Executed via SQLAlchemy Core `COUNT(*)` + `LIMIT`/`OFFSET` inside short-lived connections (`_paginate_warehouse_query`), never loading full tables into Python.
- **SQL injection & sort safety:** All filter values use bound parameters (with escaped `LIKE` wildcards); `sort_by` is allowlisted via Pydantic `Literal[...]` mapped to explicit SQLAlchemy `Column` objects with deterministic secondary tie-breaker sorting (`product_key`, `customer_key`, or `(order_id, order_item_id, sales_key)`).
- **Workspace/project isolation:** Every query filters by `workspace_id = :ws AND project_id = :proj`. Sales joins match `dim_products` and `dim_customers` on `(workspace_id, project_id, product_key)` and `(workspace_id, project_id, customer_key)`.

---

## 4. Frontend Integration

- Created `frontend/src/components/warehouse/WarehouseExplorerPanel.tsx` and wired it into `frontend/src/pages/ProjectDetailPage.tsx` (`Warehouse` tab).
- Added typed contracts (`PaginatedWarehouseResponse`, `WarehouseProduct`, `WarehouseCustomer`, `WarehouseSale`) in `frontend/src/types/api.ts` and `warehouseApi` + structured `ApiClientError.code` handling in `frontend/src/api/client.ts`.
- Supports `Products`, `Customers`, and `Sales Facts` sub-tabs, 300ms debounced search, filter reset, server-driven pagination/sorting, INR currency formatting, and explicit loading, empty-warehouse, no-filter-match, `WAREHOUSE_UNAVAILABLE` (503), and retryable error states.

---

## 5. Verification Results

- **Python Pytest Suite (`.venv/bin/pytest`)**: **61 passed, 1 warning in 4.44s** (including `tests/test_warehouse_explorer.py` covering `503 WAREHOUSE_UNAVAILABLE`, auth, validation, pagination, filtering, sorting, empty warehouse, cross-workspace isolation, and same-workspace cross-project isolation with overlapping natural IDs).
- **Frontend (`frontend/`)**: `npm run build` (`1.82s`), `npm run lint` (`0` errors), `npm test` (**9 passed** across 3 test files).
- **CLI Incremental Regression (`pipecraft_test`)**: `DB_NAME=pipecraft_test .venv/bin/python -m src.main run --mode incremental` completed `run_id=1` (`status=success`).
- **Production `pipecraft` DB**: Untouched (`prod_runs=8`, `prod_max_run=8`).

---

## 6. Known Limitations

- Warehouse Explorer requires `PLATFORM_PERSISTENCE=postgres`; `memory` mode intentionally returns `503 WAREHOUSE_UNAVAILABLE`.
- Category, segment, country, and order-status filters use free-text inputs in the UI rather than pre-fetched distinct dropdowns (can be added in a later enhancement if needed).
- Data Quality (`Phase 4C`) and Analytics Dashboard (`Phase 4D`) remain to be implemented.
