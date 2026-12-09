# PipeCraft Sample Datasets

Generated deterministically via `src/utils/sample_data.py` with `DEFAULT_SEED = 42`.

## `customers.csv` (29 rows total)
- **25 valid customer profiles** (`CUST-0001` through `CUST-0025`) with realistic names, emails, cities, segments, and signup dates.
  - Note: `CUST-0002` includes intentional leading/trailing whitespace and mixed-case email/city to test normalization.
- **4 intentional data-quality issues**:
  1. Duplicate `customer_id` (`CUST-0003` duplicated)
  2. Missing `customer_id` (`""`)
  3. Missing `email` (`CUST-9001`)
  4. Invalid `signup_date` (`CUST-9002`, `"2025-99-99"`)

## `orders.csv` (56 rows total)
- **50 valid order line items** across 20 multi-item orders (`ORD-1001` through `ORD-1020`, 2–3 items per order) referencing valid `CUST-0001..CUST-0025` and DummyJSON product IDs `1..30`.
- **6 intentional data-quality issues**:
  1. Duplicate composite key `(order_id, order_item_id)` (`ORD-1001`, item `2`)
  2. Missing `order_id` (`""`)
  3. Invalid `quantity = 0` (`ORD-9001`)
  4. Invalid `quantity = -3` (`ORD-9002`)
  5. Invalid `order_date = "not-a-date"` (`ORD-9003`)
  6. Missing `customer_id` (`ORD-9004`)
