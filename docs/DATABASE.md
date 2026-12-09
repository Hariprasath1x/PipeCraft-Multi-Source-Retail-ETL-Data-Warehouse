# PipeCraft Database Architecture

## 1. Database & Schema Organization

PipeCraft uses two isolated PostgreSQL 16 databases:
- `pipecraft` — local development warehouse
- `pipecraft_test` — isolated test database used exclusively by `pytest`

Each database is organized into three logical schemas:

| Schema | Purpose | Tables |
|---|---|---|
| `staging` | Batch landing zone for validated records | `stg_products`, `stg_customers`, `stg_orders` |
| `warehouse` | Star-schema analytical layer | `dim_products`, `dim_customers`, `fact_sales` |
| `metadata` | Pipeline execution logs & incremental watermarks | `etl_pipeline_runs`, `etl_watermarks` |

## 2. Star-Schema ER Diagram

```mermaid
erDiagram
    dim_products {
        INTEGER product_key PK
        INTEGER product_id UK
        VARCHAR title
        VARCHAR category
        VARCHAR brand
        VARCHAR sku
        NUMERIC unit_price
        NUMERIC discount_percentage
        NUMERIC rating
        INTEGER stock
        VARCHAR availability_status
        TIMESTAMPTZ source_created_at
        TIMESTAMPTZ source_updated_at
        TIMESTAMPTZ loaded_at
        TIMESTAMPTZ updated_at
    }

    dim_customers {
        INTEGER customer_key PK
        VARCHAR customer_id UK
        VARCHAR full_name
        VARCHAR email
        VARCHAR city
        VARCHAR country
        VARCHAR segment
        DATE signup_date
        TIMESTAMPTZ source_updated_at
        TIMESTAMPTZ loaded_at
        TIMESTAMPTZ updated_at
    }

    fact_sales {
        INTEGER sales_key PK
        VARCHAR order_id
        INTEGER order_item_id
        INTEGER product_key FK
        INTEGER customer_key FK
        DATE order_date
        INTEGER quantity
        NUMERIC unit_price
        NUMERIC discount_amount
        NUMERIC net_amount
        VARCHAR order_status
        TIMESTAMPTZ source_updated_at
        TIMESTAMPTZ loaded_at
        TIMESTAMPTZ updated_at
    }

    dim_products ||--o{ fact_sales : "product_key"
    dim_customers ||--o{ fact_sales : "customer_key"
```

## 3. Table Reference

### Staging Layer (`staging.*`)
Staging tables mirror the cleaned Pandas DataFrames and are refreshed per batch (`TRUNCATE` + batch `INSERT` inside the load transaction). They hold no foreign key constraints so batch landing remains decoupled from warehouse surrogate keys.
- **`staging.stg_products`**: `product_id`, `title`, `category`, `brand`, `sku`, `unit_price`, `discount_percentage`, `rating`, `stock`, `availability_status`, `source_created_at`, `source_updated_at`, `staged_at`.
- **`staging.stg_customers`**: `customer_id`, `full_name`, `email`, `city`, `country`, `segment`, `signup_date`, `source_updated_at`, `staged_at`.
- **`staging.stg_orders`**: `order_id`, `order_item_id`, `customer_id`, `product_id`, `order_date`, `quantity`, `unit_price`, `discount_amount`, `net_amount`, `order_status`, `updated_at`, `staged_at`.

### Warehouse Layer (`warehouse.*`)
- **`warehouse.dim_products`**: Surrogate PK `product_key` (`SERIAL`), unique natural key `product_id`.
- **`warehouse.dim_customers`**: Surrogate PK `customer_key` (`SERIAL`), unique natural key `customer_id`.
- **`warehouse.fact_sales`**:
  - **Grain**: One row per order line item.
  - **Surrogate PK**: `sales_key` (`SERIAL`).
  - **Composite Business Key**: `CONSTRAINT uq_fact_sales_order_item UNIQUE (order_id, order_item_id)`. Because a single order can contain multiple distinct products, uniqueness is enforced on `(order_id, order_item_id)` rather than `order_id` alone.
  - **Foreign Keys**: `product_key` references `warehouse.dim_products(product_key)` and `customer_key` references `warehouse.dim_customers(customer_key)`.
  - **Indexes**: `idx_fact_sales_order_date`, `idx_fact_sales_product_key`, `idx_fact_sales_customer_key`.

### Metadata Layer (`metadata.*`)
- **`metadata.etl_pipeline_runs`**: Tracks `run_id` (`BIGSERIAL PK`), `run_code`, `pipeline_name`, `run_mode`, `started_at`, `finished_at`, `status` (`running`, `success`, `failed`), `records_extracted`, `records_loaded`, `records_rejected`, `error_message`.
- **`metadata.etl_watermarks`**: Tracks `pipeline_name` (`PK`), `last_watermark_ts`, `updated_at`.

## 4. Natural Keys vs. Surrogate Keys

- **Natural keys** (`product_id`, `customer_id`) come from source systems and are used as `ON CONFLICT` targets during dimension upserts.
- **Surrogate keys** (`product_key`, `customer_key`, `sales_key`) are warehouse-generated integer primary keys. `fact_sales` joins to dimensions via surrogate integer keys for compact indexing and decoupling from source key formats.
