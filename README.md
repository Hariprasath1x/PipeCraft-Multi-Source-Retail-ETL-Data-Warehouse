# PipeCraft

**Multi-Source ETL Pipeline & Retail Data Warehouse**  
*From raw data to reliable insights.*

---

## 1. Project Overview

PipeCraft is a modular, batch-oriented Data Engineering ETL pipeline built in Python and PostgreSQL. It ingests product catalog data from a live REST API ([DummyJSON Products API](https://dummyjson.com/products)) alongside customer and order line-item datasets from CSV files, preserves immutable raw snapshots, cleans and validates records with Pandas and NumPy, quarantines invalid rows with full rejection reasons, and loads validated data into a PostgreSQL star-schema data warehouse with idempotent upserts and watermark-based incremental processing.

## 2. Problem Statement

Retail analytics teams often struggle with fragmented operational data: product catalogs live in external APIs with inconsistent optional fields (such as missing brands), while customer and order feeds arrive as CSVs containing duplicates, whitespace/casing inconsistencies, negative quantities, malformed dates, and orphaned foreign keys. Loading these sources directly into analytics tables corrupts metrics and breaks downstream reporting. PipeCraft solves this by enforcing a strict **Raw → Transform & Quarantine → Staging → Star-Schema Warehouse** architecture with full run observability.

## 3. Key Features

- **Multi-Source Ingestion**: Paginated REST API extraction (`limit`/`skip`) and schema-validated CSV ingestion.
- **Raw Data Preservation**: Timestamped JSON and CSV snapshots stored untouched under `data/raw/`.
- **Pandas & NumPy Transformation**: Type coercion, whitespace/case normalization, derived net revenue calculations, and deterministic duplicate handling.
- **Quarantine Layer**: Invalid and orphaned records are isolated under `data/rejected/<run_id>/` with all applicable failure reasons preserved.
- **PostgreSQL Star Schema**: Surrogate-key dimensions (`dim_products`, `dim_customers`) and multi-item `fact_sales` with `(order_id, order_item_id)` uniqueness.
- **Idempotent & Incremental Loading**: `INSERT ... ON CONFLICT DO UPDATE` upserts paired with `metadata.etl_watermarks` and `>=` tie-safe filtering.
- **Observability & Safety**: Run tracking in `metadata.etl_pipeline_runs`, transactional rollbacks on failure, and a mandatory `pipecraft_test` isolation guard for integration tests.
- **Single-Command CLI & Analytical SQL**: One-command execution (`python -m src.main run`) and five ready-to-run business intelligence SQL queries.

## 4. Architecture Diagram

```mermaid
flowchart LR
    subgraph Sources
        API["DummyJSON Products API"]
        CustCSV["Customers CSV"]
        OrdCSV["Orders CSV"]
    end

    subgraph Extraction["Extract & Preserve Raw"]
        APIExt["api_extractor.py"]
        CSVExt["csv_extractor.py"]
        Raw["data/raw/<br/>JSON & CSV Snapshots"]
    end

    subgraph Transform["Transform, Validate & Quarantine"]
        Clean["Pandas Cleaning &<br/>Standardization"]
        Val["Validation &<br/>Referential Integrity"]
        Quar["Quarantine<br/>data/rejected/&lt;run_id&gt;/"]
    end

    subgraph WarehouseDB["PostgreSQL (pipecraft)"]
        Stg["staging.*<br/>stg_products, stg_customers, stg_orders"]
        DimP["warehouse.dim_products"]
        DimC["warehouse.dim_customers"]
        Fact["warehouse.fact_sales"]
        Meta["metadata.*<br/>etl_pipeline_runs, etl_watermarks"]
    end

    Analytics["Analytical SQL<br/>sql/analytics/*.sql"]

    API --> APIExt --> Raw
    CustCSV --> CSVExt --> Raw
    OrdCSV --> CSVExt --> Raw

    APIExt --> Clean
    CSVExt --> Clean
    Clean --> Val
    Val -->|Rejected Rows| Quar
    Val -->|Validated Rows| Stg

    Stg --> DimP
    Stg --> DimC
    DimP -->|Surrogate Keys| Fact
    DimC -->|Surrogate Keys| Fact
    Stg --> Fact

    Fact --> Analytics
    DimP --> Analytics
    DimC --> Analytics
    Meta -.->|Watermarks & Run Logs| Stg
```

## 5. Technology Stack

| Layer | Technology |
|---|---|
| Language | Python 3.13 |
| Data Processing | Pandas 3.1.2, NumPy 2.5.5 |
| HTTP Ingestion | Requests 2.34.2 |
| Database & ORM/Core | PostgreSQL 16, SQLAlchemy 2.1.10, psycopg v3 (`psycopg[binary]` 3.3.10) |
| Configuration | `python-dotenv` 1.2.4 |
| Testing | Pytest 8.4.2 |

## 6. Data Sources & Dataset Description

- **Products (Live REST API)**: Fetched from `https://dummyjson.com/products` using `limit`/`skip` pagination (`194` products). Note: 92 products omit `brand` in the API payload and are standardized to `"Generic"` during transformation.
- **Customers (Synthetic CSV)**: `data/sample/customers.csv` (`29` rows) generated deterministically (`seed=42`) via `src/utils/sample_data.py`. Includes `25` valid profiles (`CUST-0001`–`CUST-0025`, with a cleanable whitespace/casing quirk on `CUST-0002`) and `4` intentional data-quality issues.
- **Orders (Synthetic CSV)**: `data/sample/orders.csv` (`56` rows) generated deterministically (`seed=42`). Includes `50` valid order line items across `20` multi-item orders (`ORD-1001`–`ORD-1020`) and `6` intentional data-quality issues.

> **Disclosure**: Product data comes from DummyJSON, while customer and order datasets are synthetic. The pipeline runs locally against PostgreSQL 16; cloud deployment is not implemented.

## 7. Project Directory Structure

```text
pipecraft/
├── .env.example
├── .gitignore
├── pytest.ini
├── requirements.txt
├── README.md
├── config/
│   └── settings.py                  # Environment-based configuration
├── data/
│   ├── sample/                      # Deterministic sample CSVs & documentation
│   ├── raw/                         # Timestamped raw JSON/CSV snapshots (gitignored)
│   └── rejected/                    # Per-run quarantined CSVs (gitignored)
├── docs/
│   ├── DATABASE.md                  # Schema, ER diagram, keys & grain
│   ├── ETL_WORKFLOW.md              # Step-by-step flow & watermark lifecycle
│   └── DATA_QUALITY.md              # Validation rules & quarantine details
├── sql/
│   ├── ddl/
│   │   ├── 01_create_schemas_and_tables.sql
│   │   └── 02_phase4_safe_migrations.sql
│   └── analytics/
│       ├── 01_sales_summary.sql
│       ├── 02_top_products.sql
│       ├── 03_category_performance.sql
│       ├── 04_customer_analysis.sql
│       └── 05_monthly_sales_trend.sql
├── src/
│   ├── main.py                      # Single-command CLI entrypoint
│   ├── pipeline.py                  # End-to-end ETL orchestrator
│   ├── db/connection.py             # SQLAlchemy + psycopg v3 engine helpers
│   ├── extract/
│   │   ├── api_extractor.py         # DummyJSON paginated extractor
│   │   └── csv_extractor.py         # CSV reader & header validator
│   ├── transform/
│   │   ├── coordinator.py           # Ordered transformation runner
│   │   ├── product_transformer.py   # Product cleaning & validation
│   │   ├── customer_transformer.py  # Customer cleaning & validation
│   │   ├── order_transformer.py     # Order validation & FK integrity
│   │   ├── validators.py            # Shared Pandas/NumPy validation helpers
│   │   └── quarantine.py            # Rejected-record CSV writer
│   ├── load/
│   │   ├── staging_loader.py        # Batch staging table refresh
│   │   ├── warehouse_loader.py      # Dimension/fact upserts & key resolution
│   │   └── metadata_loader.py       # Run logging & watermark persistence
│   └── utils/
│       ├── logger.py                # Console & file logging
│       └── sample_data.py           # Deterministic CSV generator
└── tests/
    ├── conftest.py                  # pipecraft_test fixtures & safety guard
    ├── test_extractors.py
    ├── test_transformers.py
    └── test_warehouse_and_pipeline.py
```

## 8. Database Architecture

The `pipecraft` PostgreSQL database is organized into three schemas (mirrored in `pipecraft_test` for automated testing):
- **`staging`**: Batch landing tables (`stg_products`, `stg_customers`, `stg_orders`) refreshed per run with validated records only.
- **`warehouse`**: Star-schema analytical tables (`dim_products`, `dim_customers`, `fact_sales`).
- **`metadata`**: Operational control tables (`etl_pipeline_runs`, `etl_watermarks`).

See [docs/DATABASE.md](docs/DATABASE.md) for the full ER diagram and column-level details.

## 9. Star-Schema Explanation

- **`warehouse.dim_products`**: Uses surrogate key `product_key` (`SERIAL PK`) and natural key `product_id` (`UNIQUE`). Stores descriptive attributes (`title`, `category`, `brand`, `sku`, `unit_price`, `discount_percentage`, `rating`, `stock`, `availability_status`).
- **`warehouse.dim_customers`**: Uses surrogate key `customer_key` (`SERIAL PK`) and natural key `customer_id` (`UNIQUE`). Stores customer attributes (`full_name`, `email`, `city`, `country`, `segment`, `signup_date`).
- **`warehouse.fact_sales`**: Grain is **one row per order line item**. References `dim_products(product_key)` and `dim_customers(customer_key)`, and enforces uniqueness on `(order_id, order_item_id)` so multi-item orders are preserved without collisions.

## 10. ETL Workflow (Step by Step)

1. Generate a unique `run_code` and record a `running` entry in `metadata.etl_pipeline_runs`.
2. Extract products (DummyJSON API) and customers/orders (CSVs), saving raw snapshots to `data/raw/`.
3. Transform and validate in dependency order (`products` → `customers` → `orders`), quarantining rejected rows to `data/rejected/<run_id>/`.
4. Within a single PostgreSQL transaction:
   - Truncate and batch-load `staging.*` tables.
   - Filter records using `metadata.etl_watermarks` (when running in `incremental` mode).
   - Upsert `dim_products` and `dim_customers`, resolve surrogate keys, and upsert `fact_sales`.
   - Advance `metadata.etl_watermarks` only after warehouse upserts succeed.
5. Mark the run `success` (or roll back the data transaction and mark `failed` with the error message).

See [docs/ETL_WORKFLOW.md](docs/ETL_WORKFLOW.md) for the workflow diagram and transaction details.

## 11. Data Quality & Quarantine Strategy

Invalid records are never silently dropped. Every validation check appends failure reasons to a per-row `ValidationAccumulator`, allowing a single row to retain multiple rejection reasons (e.g., `invalid_quantity; negative_net_amount`). Rejected rows are written with their original source values, `source_name`, `rejection_reasons`, and `pipeline_run_id` to `data/rejected/<run_id>/<source>_rejected.csv`. See [docs/DATA_QUALITY.md](docs/DATA_QUALITY.md).

## 12. Incremental Loading & Idempotency

- **Watermarks**: `metadata.etl_watermarks` stores the latest processed source timestamp (`source_updated_at` / `updated_at`) per source.
- **Tie-Safe Filtering**: Incremental selection uses `>= watermark` so records sharing a boundary timestamp are not skipped.
- **Idempotency**: Warehouse tables use PostgreSQL `INSERT ... ON CONFLICT DO UPDATE` on natural/business keys (`product_id`, `customer_id`, and `(order_id, order_item_id)`), ensuring reruns never create duplicate rows.

## 13. Pipeline Metadata & Monitoring

`metadata.etl_pipeline_runs` logs `run_id`, `run_code`, `pipeline_name`, `run_mode`, `started_at`, `finished_at`, `status` (`running`, `success`, `failed`), `records_extracted`, `records_loaded`, `records_rejected`, and `error_message`. Metadata commits are isolated from the main data transaction so failures are always recorded.

## 14. Analytical SQL Use Cases

Five analytical queries in `sql/analytics/` query the `warehouse` star schema:
1. `01_sales_summary.sql` — Total orders, line items, units sold, gross/net revenue, discounts, and AOV.
2. `02_top_products.sql` — Top 10 products by net revenue and units sold.
3. `03_category_performance.sql` — Revenue share percentage and volume by category.
4. `04_customer_analysis.sql` — Customer lifetime net spend, order counts, and purchase date range.
5. `05_monthly_sales_trend.sql` — Monthly revenue and discount trends via `DATE_TRUNC`.

## 15. Installation & Configuration

**Prerequisites**: Python 3.13+, PostgreSQL 16+

```bash
git clone <your-repo-url>
cd pipecraft

python3.13 -m venv .venv
source .venv/bin/activate

python -m pip install -r requirements.txt
cp .env.example .env
# Edit .env with your local PostgreSQL username/password
```

## 16. Database Setup

Create the development and isolated test databases, then apply the DDL and migration scripts:

```bash
psql -d postgres -c "CREATE DATABASE pipecraft;"
psql -d postgres -c "CREATE DATABASE pipecraft_test;"

psql -d pipecraft -f sql/ddl/01_create_schemas_and_tables.sql
psql -d pipecraft -f sql/ddl/02_phase4_safe_migrations.sql

psql -d pipecraft_test -f sql/ddl/01_create_schemas_and_tables.sql
psql -d pipecraft_test -f sql/ddl/02_phase4_safe_migrations.sql
```

## 17. How to Execute the Pipeline

Run the full ETL pipeline with a single command:

```bash
# Incremental mode (default, watermark-based)
python -m src.main run --mode incremental

# Full reload mode (re-processes all valid staged records into warehouse)
python -m src.main run --mode full
```

To run analytical queries against the warehouse:

```bash
psql -d pipecraft -f sql/analytics/01_sales_summary.sql
```

## 18. How to Run Tests

Integration tests execute strictly against `pipecraft_test` and include a safety guard (`assert_safe_test_database`) that aborts if connected to any other database:

```bash
pytest
```

## 19. Verified Execution Results

Verified on local PostgreSQL 16.15 and Python 3.13.14:

- **Pytest Suite**: `23 passed in 1.08s` (`11` extractor unit tests, `5` transformer/quarantine unit tests, `7` staging/warehouse/watermark/pipeline/CLI integration tests).
- **Run 1 (`incremental`)**: Extracted `279` (`194` products, `29` customers, `56` order items), quarantined `10` (`4` customers, `6` orders), loaded `194` `dim_products`, `25` `dim_customers`, and `50` `fact_sales` rows.
- **Run 2 (`incremental` rerun)**: Boundary-tie filtering re-processed `4` rows (`1` product, `1` customer, `2` order items) idempotently; final warehouse counts remained `194` products, `25` customers, and `50` fact rows with zero duplicates.
- **Analytical Output (`01_sales_summary.sql`)**: `20` orders, `50` order items, `156` units sold, `9846.80` gross revenue, `485.62` discounts, `9361.18` net revenue, `468.06` average order value.

## 20. Known Limitations

- **Timestamp-Based Incremental Watermarks**: Cannot detect hard deletes at the source and would skip late-arriving records whose `updated_at` is older than the current watermark.
- **Synthetic Order/Customer Feeds**: Customer and order CSVs are deterministic synthetic datasets rather than live POS/CRM streams.
- **Local Execution**: Designed for single-machine batch execution against local PostgreSQL; no cloud deployment or distributed orchestration is included.

## 21. Future Improvements

- Add Slowly Changing Dimension (SCD Type 2) history tracking for product prices and customer segments.
- Support soft-delete / tombstones or CDC log ingestion to handle source deletions.
- Containerize PostgreSQL and the pipeline runner with Docker Compose for one-step portable setup.
- Add CI (GitHub Actions) to run `pytest` against a PostgreSQL service container on every pull request.
