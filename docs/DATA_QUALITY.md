# PipeCraft Data Quality & Quarantine

## 1. Validation & Normalization Rules

### Products (`src/transform/product_transformer.py`)
- **Required fields**: Positive integer `product_id`, non-empty trimmed `title`.
- **Standardization**: Trims whitespace; lowercases `category` (default `"uncategorized"`); normalizes missing/blank `brand` (92 of 194 DummyJSON items) to `"Generic"`.
- **Numeric & range checks**: `unit_price >= 0`, `0 <= discount_percentage <= 100`, `0 <= rating <= 5` (when provided), integer `stock >= 0`.
- **Deduplication**: Retains the first valid `product_id` occurrence; quarantines subsequent duplicates.

### Customers (`src/transform/customer_transformer.py`)
- **Required fields**: Non-empty `customer_id`, `full_name`, and `email`.
- **Normalization**: Trims whitespace, lowercases `email`, title-cases `city`, `country`, and `segment` (handling intentional quirks such as `CUST-0002` without rejecting them).
- **Format & date checks**: Validates email format (`^[^@\s]+@[^@\s]+\.[^@\s]+$`) and parses `signup_date` and optional `updated_at`.
- **Deduplication**: Retains the first valid `customer_id` deterministically; quarantines subsequent duplicates.

### Orders (`src/transform/order_transformer.py`)
- **Required fields**: Non-empty `order_id` and `customer_id`; positive integer `order_item_id` and `product_id`.
- **Quantity & monetary checks**: Integer `quantity > 0`, `unit_price >= 0`, `discount_amount >= 0`, and derived `net_amount = round(quantity * unit_price - discount_amount, 2) >= 0`.
- **Date checks**: Parses `order_date` and `updated_at`.
- **Referential integrity**: Rejects rows referencing unknown `customer_id` or `product_id` against the cleaned dimension sets.
- **Deduplication**: Retains the first valid `(order_id, order_item_id)` combination; preserves multiple distinct items per order.

## 2. Multiple Rejection Reasons & Quarantine Format

`ValidationAccumulator` evaluates all rules per row without short-circuiting. If a record fails multiple checks (for example, `quantity = -3` causing both `invalid_quantity` and `negative_net_amount`), all reasons are joined with `"; "` in `rejection_reasons`.

Rejected rows are saved to `data/rejected/<run_id>/<source>_rejected.csv` containing:
- All original unmutated source columns
- `rejection_reasons`
- `source_name`
- `pipeline_run_id`

## 3. Verified Sample Reconciliation

From the verified end-to-end run against DummyJSON and `data/sample/`:

| Dataset | Input | Valid | Rejected | Reconciliation (`input = valid + rejected`) | Rejection Breakdown |
|---|---:|---:|---:|---|---|
| `products` | 194 | 194 | 0 | `194 = 194 + 0` | None |
| `customers` | 29 | 25 | 4 | `29 = 25 + 4` | `duplicate_customer_id: 1`, `invalid_signup_date: 1`, `missing_customer_id: 1`, `missing_email: 1` |
| `orders` | 56 | 50 | 6 | `56 = 50 + 6` | `duplicate_order_item: 1`, `invalid_order_date: 1`, `invalid_quantity: 2`, `missing_customer_id: 1`, `missing_order_id: 1`, `negative_net_amount: 1` |
