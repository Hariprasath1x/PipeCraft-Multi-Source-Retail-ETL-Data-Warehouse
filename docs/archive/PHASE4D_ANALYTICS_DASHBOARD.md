# PipeCraft 2.0 — Phase 4D: Analytics Dashboard

**Status:** Implemented and verified against `pipecraft_test`.
**Important:** Production `PLATFORM_PERSISTENCE` in `.env` remains `memory`; production `pipecraft` has **not** been modified.

---

## 1. Endpoint Contract

- `GET /api/v1/projects/{project_id}/analytics/overview`
  - Protected by `Depends(require_project_access)` (`workspace_id` derived from authenticated project ownership, never from query parameters).
  - Query parameters: `date_from`, `date_to` (validated `date_from <= date_to`, otherwise HTTP `400`), `order_status`, `top_limit (1..25, default 10)`.
  - Returns `AnalyticsOverviewResponse`:
    - `kpis`: `total_orders`, `total_order_items`, `total_units_sold`, `gross_revenue`, `total_discounts`, `total_net_revenue`, `avg_order_value`.
    - `monthly_trend`: Monthly `sales_month`, `total_orders`, `total_order_items`, `total_units_sold`, `monthly_net_revenue`, `monthly_discounts`.
    - `top_products`: Top N products ordered by `net_revenue DESC, units_sold DESC, product_id ASC`.
    - `category_performance`: Per-category `products_with_sales` (distinct products appearing in filtered sales), revenue, discounts, orders, units, and `revenue_share_pct`.
    - `customer_segments`: Per-segment `customers_with_orders` (distinct customers appearing in filtered sales), orders, units, `net_revenue`, and `avg_order_value`.
  - Returns HTTP `503` (`code: "ANALYTICS_UNAVAILABLE"`) in `memory` mode.

---

## 2. Revenue Definitions & Aggregation Strategy

All aggregations execute in PostgreSQL via SQLAlchemy Core (`func.sum`, `func.count`, `func.distinct`, `func.date_trunc`) with `WHERE workspace_id = :ws AND project_id = :proj` on `fact_sales` and composite `(workspace_id, project_id, product_key/customer_key)` joins:
- **Gross Revenue:** `SUM(quantity * unit_price)`
- **Total Discounts:** `SUM(discount_amount)`
- **Total Net Revenue:** `SUM(net_amount)`
- **Total Orders:** `COUNT(DISTINCT order_id)` (never line-item `COUNT(*)`)
- **Average Order Value (AOV):** `SUM(net_amount) / NULLIF(COUNT(DISTINCT order_id), 0)`

---

## 3. Frontend Integration

- Created `frontend/src/components/analytics/AnalyticsDashboardPanel.tsx` and wired it into `frontend/src/pages/ProjectDetailPage.tsx` (`Analytics` tab).
- Added typed contracts in `frontend/src/types/api.ts` and `analyticsApi.overview` in `frontend/src/api/client.ts`.
- Renders KPI `StatCard`s (INR formatted), Recharts `LineChart` (Monthly Net Revenue Trend) and `BarChart` (Revenue by Product Category), `DataTable`s (Top-Selling Products and Customer Segment Performance), date/status filters, and loading/empty/`ANALYTICS_UNAVAILABLE`/retryable error states.

---

## 4. Verification Results

- **Python Pytest Suite (`.venv/bin/pytest`)**: **67 passed, 1 warning in 7.00s** (including `tests/test_analytics.py` covering `503 ANALYTICS_UNAVAILABLE`, auth, multi-item order KPI accuracy, date/status filtering, empty project, same-workspace cross-project isolation, and cross-workspace isolation).
- **Frontend (`frontend/`)**: `npm run build` (`2.05s`), `npm run lint` (`0` errors), `npm test` (**16 passed** across 5 test files, including 3 tests in `AnalyticsDashboardPanel.test.tsx`).
- **CLI Incremental Regression (`pipecraft_test`)**: `DB_NAME=pipecraft_test .venv/bin/python -m src.main run --mode incremental` completed `run_id=1` (`status=success`).
- **Production `pipecraft` DB**: Untouched (`prod_runs=8`, `prod_max_run=8`).

---

## 5. Known Limitations

- Profit, margin, COGS, and inventory turnover are intentionally omitted because the warehouse schema does not store `cost_price`.
- Analytics Dashboard requires `PLATFORM_PERSISTENCE=postgres`; `memory` mode returns `503 ANALYTICS_UNAVAILABLE`.
