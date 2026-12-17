# PipeCraft 2.0 — Synthetic Retail Demo Dataset

Deterministic, clean synthetic retail dataset for demonstrating PipeCraft 2.0 end-to-end ingestion, mapping, ETL execution, data quality, warehouse exploration, and analytics.

## Files & Row Counts

| File | Rows | Primary Key | Foreign Keys |
|---|---:|---|---|
| `products.csv` | 100 | `product_id` (int `1..100`) | — |
| `customers.csv` | 250 | `customer_id` (`CUST-0001..CUST-0250`) | — |
| `orders.csv` | 1,000 | `order_item_id` (int `1..1000`) | `customer_id`, `product_id` |

## Generation & Validation

```bash
.venv/bin/python sample_data/retail_demo/generate_and_validate.py
```

Uses `random.Random(42)` for reproducible output, enforces 100% referential integrity, non-negative prices/quantities/stock, valid ISO dates, and validates canonical headers against `backend/app/services/csv_inspector.py`.
