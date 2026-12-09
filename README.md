# PipeCraft

**Multi-Source ETL Pipeline & Retail Data Warehouse**  
*From raw data to reliable insights.*

[![Python 3.13](https://img.shields.io/badge/Python-3.13.14-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Pandas](https://img.shields.io/badge/Pandas-3.1.2-150458?logo=pandas&logoColor=white)](https://pandas.pydata.org/)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![SQLAlchemy 2.x](https://img.shields.io/badge/SQLAlchemy-2.1.10-D71F00)](https://www.sqlalchemy.org/)
[![Pytest](https://img.shields.io/badge/Pytest-8.4.2-0A9EDC?logo=pytest&logoColor=white)](https://docs.pytest.org/)

PipeCraft is a Python-based batch ETL pipeline that integrates product catalog data from a REST API and customer/order data from CSV files, validates and transforms incoming records with Pandas and NumPy, quarantines invalid rows, and loads clean data into a PostgreSQL star-schema data warehouse for analytical querying.

---

## Table of Contents

- [1. Project Overview](#1-project-overview)
- [2. Problem Statement](#2-problem-statement)
- [3. Proposed Solution](#3-proposed-solution)
- [4. Key Features](#4-key-features)
- [5. Architecture Overview](#5-architecture-overview)
- [6. End-to-End ETL Workflow](#6-end-to-end-etl-workflow)
- [7. Data Modeling and Database Design](#7-data-modeling-and-database-design)
- [8. Data Quality and Quarantine](#8-data-quality-and-quarantine)
- [9. Incremental Loading and Reliability](#9-incremental-loading-and-reliability)
- [10. Analytics and Business Value](#10-analytics-and-business-value)
- [11. Technology Stack — Why These Technologies?](#11-technology-stack--why-these-technologies)
- [12. Project Structure](#12-project-structure)
- [13. Prerequisites](#13-prerequisites)
- [14. Installation and Setup](#14-installation-and-setup)
- [15. Quick Start](#15-quick-start)
- [16. Running Tests](#16-running-tests)
- [17. Sample Analytics](#17-sample-analytics)
- [18. Results and Verification](#18-results-and-verification)
- [19. Limitations and Future Enhancements](#19-limitations-and-future-enhancements)
- [20. Conclusion](#20-conclusion)

---

## 1. Project Overview

PipeCraft is an end-to-end batch Data Engineering pipeline built to demonstrate production-aligned ETL patterns using Python and PostgreSQL. It solves a common retail analytics challenge: combining disparate operational data sources—an external REST API and local CSV feeds—into a single, query-ready dimensional warehouse without losing auditability or corrupting downstream metrics.

**Who benefits from this system:**
- **Data & Analytics Teams** receive clean, deduplicated, referentially intact star-schema tables ready for SQL reporting.
- **Operations & Engineering Teams** gain per-run audit logs, raw source snapshots, quarantined bad records with clear failure reasons, and safe incremental reruns.

**What the pipeline produces:**
1. Immutable raw JSON and CSV snapshots under `data/raw/`.
2. Quarantined invalid records under `data/rejected/<run_id>/`.
3. Populated `staging`, `warehouse` (`dim_products`, `dim_customers`, `fact_sales`), and `metadata` tables in PostgreSQL.
4. Verified business intelligence outputs via SQL queries in `sql/analytics/`.

---

## 2. Problem Statement

Retail businesses rarely receive clean, unified data. Instead, operational data arrives from multiple systems with different schemas and reliability guarantees:

- **Multiple Data Sources**: Product catalogs live in external REST APIs, while customer profiles and order transactions arrive as flat CSV exports.
- **Inconsistent Formats & Missing Values**: Emails contain mixed casing and leading/trailing spaces; optional API attributes (such as `brand`) are omitted on generic items.
- **Invalid & Duplicate Records**: Order feeds may include zero or negative quantities, malformed dates, duplicate line items, or references to unknown customers and products.
- **Repeated Ingestion & Consistency Risks**: Re-running a naive `INSERT` script creates duplicate rows, while a partial failure mid-load leaves the warehouse in an inconsistent state.
- **Lack of Analytical Structure**: Querying raw JSON or flat CSVs directly is slow, error-prone, and lacks foreign-key guarantees.

**Example:** A retail order export contains two valid line items for `ORD-1001`, a duplicate of `(ORD-1001, 2)`, and an invalid row `ORD-9002` with `quantity = -3`. Loading this directly into a reporting table inflates revenue, breaks uniqueness, and distorts average order value.

---

## 3. Proposed Solution

PipeCraft addresses each operational challenge with a dedicated architectural layer:

| Business / Data Problem | PipeCraft Solution |
|---|---|
| Multiple source formats | Paginated REST API extractor (`api_extractor.py`) and schema-checked CSV extractor (`csv_extractor.py`) |
| Loss of original source payloads | Timestamped raw JSON and CSV snapshots saved untouched under `data/raw/` |
| Inconsistent text, dates, and missing fields | Pandas & NumPy standardization (`product_transformer.py`, `customer_transformer.py`, `order_transformer.py`) |
| Invalid, duplicate, or orphaned records | Non-short-circuiting `ValidationAccumulator` and per-run quarantine CSVs under `data/rejected/<run_id>/` |
| Repeated ingestion & duplicate rows | Timestamp-based watermarks (`>=` tie-safe) paired with PostgreSQL `ON CONFLICT DO UPDATE` upserts |
| Unstructured analytical storage | Star schema in `warehouse` schema (`dim_products`, `dim_customers`, `fact_sales`) with surrogate keys |
| Partial-load corruption on failure | Explicit SQLAlchemy transaction boundaries with automatic rollback |
| Lack of execution visibility | Run history in `metadata.etl_pipeline_runs` and watermarks in `metadata.etl_watermarks` |
| Business reporting needs | Five analytical SQL queries in `sql/analytics/` |

---

## 4. Key Features

- **Multi-Source Extraction**: Fetches all products from the DummyJSON REST API and ingests customer and order CSV datasets.
- **Paginated REST API Extraction**: Respects `total`, `limit`, and `skip` with configurable request timeouts and HTTP/JSON error handling.
- **CSV Ingestion**: Validates required column headers before processing without mutating source values.
- **Raw Snapshot Preservation**: Copies original API responses and CSV files to `data/raw/` before any transformation.
- **Data Transformation**: Normalizes whitespace, email casing, title casing, date/timestamp types, missing `brand` defaults (`Generic`), and computes `net_amount`.
- **Data Quality Validation**: Enforces required fields, numeric ranges, positive quantities, valid dates, deterministic deduplication, and referential integrity.
- **Rejected-Record Quarantine**: Saves failed rows with original values, `source_name`, all applicable `rejection_reasons`, and `pipeline_run_id`.
- **PostgreSQL Staging Layer**: Refreshes `staging.stg_products`, `staging.stg_customers`, and `staging.stg_orders` in batch per run.
- **Star-Schema Warehouse**: Loads `warehouse.dim_products`, `warehouse.dim_customers`, and `warehouse.fact_sales` with foreign key constraints.
- **Surrogate Key Resolution**: Maps natural keys (`product_id`, `customer_id`) to warehouse-generated integer surrogate keys (`product_key`, `customer_key`).
- **Incremental Loading**: Filters records using `metadata.etl_watermarks` (`source_updated_at >= last_watermark_ts`).
- **Idempotent UPSERT**: Uses PostgreSQL `INSERT ... ON CONFLICT DO UPDATE` on natural/business keys so reruns never create duplicates.
- **Transaction Handling**: Wraps staging + warehouse + watermark updates in one atomic transaction that rolls back on error.
- **Pipeline Execution Tracking**: Records `running`, `success`, and `failed` runs in `metadata.etl_pipeline_runs` in isolated transactions.
- **Analytical SQL Queries**: Five ready-to-run business queries under `sql/analytics/`.
- **Automated Testing**: 23 Pytest unit and integration tests using an isolated `pipecraft_test` database with a mandatory safety guard.

---

## 5. Architecture Overview

```mermaid
flowchart TB
    subgraph Sources["Data Sources"]
        API["DummyJSON Products API<br/>(REST JSON, paginated)"]
        CustCSV["Customers CSV<br/>(data/sample/customers.csv)"]
        OrdCSV["Orders CSV<br/>(data/sample/orders.csv)"]
    end

    subgraph Extraction["Extraction & Raw Layer"]
        APIExt["api_extractor.py"]
        CSVExt["csv_extractor.py"]
        Raw[("data/raw/<br/>Timestamped JSON & CSV Snapshots")]
    end

    subgraph Transformation["Transformation & Quarantine"]
        Coord["coordinator.py<br/>(Products -> Customers -> Orders)"]
        Val["Cleaning, Validation &<br/>Referential Integrity"]
        Quar[("Quarantine<br/>data/rejected/&lt;run_id&gt;/")]
    end

    subgraph Postgres["PostgreSQL 16 (pipecraft)"]
        Staging["staging schema<br/>stg_products | stg_customers | stg_orders"]
        subgraph Warehouse["warehouse schema (Star Schema)"]
            DimP["dim_products"]
            DimC["dim_customers"]
            Fact["fact_sales"]
        end
        Meta["metadata schema<br/>etl_pipeline_runs | etl_watermarks"]
    end

    subgraph Analytics["Analytics"]
        SQL["sql/analytics/*.sql<br/>Revenue, Top Products, Categories, Customers, Trends"]
    end

    API --> APIExt
    CustCSV --> CSVExt
    OrdCSV --> CSVExt

    APIExt --> Raw
    CSVExt --> Raw
    APIExt --> Coord
    CSVExt --> Coord

    Coord --> Val
    Val -->|Rejected Rows| Quar
    Val -->|Valid Rows| Staging

    Staging --> DimP
    Staging --> DimC
    Staging --> Fact
    DimP -->|product_key FK| Fact
    DimC -->|customer_key FK| Fact

    Meta -.->|Read/Update Watermarks & Run Logs| Staging
    Fact --> SQL
    DimP --> SQL
    DimC --> SQL
```

---

## 6. End-to-End ETL Workflow

```mermaid
flowchart TD
    Start(["CLI: python -m src.main run"]) --> LoadCfg["Load .env via config/settings.py"]
    LoadCfg --> ConnectDB["Initialize SQLAlchemy Engine (postgresql+psycopg)"]
    ConnectDB --> StartMeta["Insert 'running' row in metadata.etl_pipeline_runs"]

    StartMeta --> ExtAPI["Extract Products from DummyJSON API"]
    ExtAPI --> ExtCSV["Extract Customers & Orders CSVs"]
    ExtCSV --> SaveRaw["Preserve Raw Snapshots in data/raw/"]

    SaveRaw --> TransProd["Transform & Validate Products"]
    TransProd --> TransCust["Transform & Validate Customers"]
    TransCust --> TransOrd["Transform & Validate Orders + FK Checks"]

    TransOrd --> Branch{"Valid vs Rejected"}
    Branch -->|Rejected| WriteQuar["Write Quarantine CSVs to data/rejected/&lt;run_id&gt;/"]
    Branch -->|Valid| BeginTx["BEGIN PostgreSQL Data Transaction"]

    BeginTx --> LoadStg["Truncate & Batch-Insert staging.*"]
    LoadStg --> ReadWM["Read metadata.etl_watermarks (if incremental)"]
    ReadWM --> UpsertDim["Upsert dim_products & dim_customers"]
    UpsertDim --> ResolveKey["Resolve Natural IDs -> Surrogate Keys"]
    ResolveKey --> UpsertFact["Upsert fact_sales on (order_id, order_item_id)"]
    UpsertFact --> AdvWM["Advance metadata.etl_watermarks"]
    AdvWM --> CommitTx["COMMIT Data Transaction"]

    CommitTx --> MarkOK["Update etl_pipeline_runs: status='success'"]
    MarkOK --> Done(["Exit 0 + Print Summary"])

    BeginTx -.->|Any Exception| RollbackTx["ROLLBACK Data Transaction<br/>(Warehouse & Watermarks unchanged)"]
    RollbackTx --> MarkFail["Update etl_pipeline_runs: status='failed'"]
    MarkFail --> FailExit(["Exit 1 + Log Exception"])
```

---

## 7. Data Modeling and Database Design

PipeCraft organizes PostgreSQL into three schemas (`staging`, `warehouse`, `metadata`), defined in [sql/ddl/01_create_schemas_and_tables.sql](sql/ddl/01_create_schemas_and_tables.sql) and [sql/ddl/02_phase4_safe_migrations.sql](sql/ddl/02_phase4_safe_migrations.sql) (see [docs/DATABASE.md](docs/DATABASE.md) for full details):

```mermaid
erDiagram
    stg_products {
        INTEGER product_id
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
        TIMESTAMPTZ staged_at
    }

    stg_customers {
        VARCHAR customer_id
        VARCHAR full_name
        VARCHAR email
        VARCHAR city
        VARCHAR country
        VARCHAR segment
        DATE signup_date
        TIMESTAMPTZ source_updated_at
        TIMESTAMPTZ staged_at
    }

    stg_orders {
        VARCHAR order_id
        INTEGER order_item_id
        VARCHAR customer_id
        INTEGER product_id
        DATE order_date
        INTEGER quantity
        NUMERIC unit_price
        NUMERIC discount_amount
        NUMERIC net_amount
        VARCHAR order_status
        TIMESTAMPTZ updated_at
        TIMESTAMPTZ staged_at
    }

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

    etl_pipeline_runs {
        BIGINT run_id PK
        VARCHAR run_code
        VARCHAR pipeline_name
        VARCHAR run_mode
        TIMESTAMPTZ started_at
        TIMESTAMPTZ finished_at
        VARCHAR status
        INTEGER records_extracted
        INTEGER records_loaded
        INTEGER records_rejected
        TEXT error_message
    }

    etl_watermarks {
        VARCHAR pipeline_name PK
        TIMESTAMPTZ last_watermark_ts
        TIMESTAMPTZ updated_at
    }

    dim_products ||--o{ fact_sales : "product_key"
    dim_customers ||--o{ fact_sales : "customer_key"
```

### Key Design Decisions
- **Fact Table Grain**: One row per **order line item** in `warehouse.fact_sales`.
- **Composite Business Key**: A single order can contain multiple distinct products. Enforcing uniqueness on `order_id` alone would drop or overwrite multi-item lines, so `fact_sales` enforces `CONSTRAINT uq_fact_sales_order_item UNIQUE (order_id, order_item_id)`.
- **Natural vs. Surrogate Keys**: `dim_products` and `dim_customers` use source natural keys (`product_id`, `customer_id`) for idempotent `ON CONFLICT` upserts, while `fact_sales` joins on compact warehouse-generated surrogate integer keys (`product_key`, `customer_key`).

---

## 8. Data Quality and Quarantine

Every dataset passes through Pandas/NumPy validation (`src/transform/`) before reaching PostgreSQL:

- **Products**: Validates positive `product_id`, non-empty `title`, `unit_price >= 0`, `0 <= discount_percentage <= 100`, `0 <= rating <= 5`, and `stock >= 0`. Normalizes missing `brand` values (92 of 194 DummyJSON items) to `"Generic"`.
- **Customers**: Trims whitespace, lowercases `email`, title-cases `city`/`country`/`segment` (preserving cleanable quirks like `CUST-0002`), validates email regex and `signup_date`, and deduplicates on `customer_id`.
- **Orders**: Validates `order_id`, `order_item_id >= 1`, `quantity > 0`, `unit_price >= 0`, `discount_amount >= 0`, `net_amount >= 0`, `order_date`, composite key `(order_id, order_item_id)` uniqueness, and referential integrity against valid `customer_id` and `product_id` sets.

### Verified Sample Reconciliation

| Dataset | Input | Valid | Rejected | Notes |
|---|---:|---:|---:|---|
| Products (DummyJSON API) | 194 | 194 | 0 | 92 missing `brand` values normalized to `Generic` |
| Customers (Synthetic CSV) | 29 | 25 | 4 | Rejected: duplicate ID, missing ID, missing email, invalid date |
| Orders (Synthetic CSV) | 56 | 50 | 6 | Rejected: duplicate line item, missing IDs, `quantity <= 0`, invalid date |

Rejected records are never silently dropped. They are written with original unmutated values, `source_name`, `rejection_reasons`, and `pipeline_run_id` to `data/rejected/<run_id>/<source>_rejected.csv`. See [docs/DATA_QUALITY.md](docs/DATA_QUALITY.md).

**Illustrative Quarantine Example** *(example format, not a live database row)*:
```csv
order_id,order_item_id,customer_id,product_id,order_date,quantity,unit_price,discount_amount,order_status,updated_at,rejection_reasons,source_name,pipeline_run_id
ORD-9002,1,CUST-0004,3,2026-02-17,-3,14.99,0.0,completed,2026-02-17T10:30:00+00:00,"invalid_quantity; negative_net_amount",orders,run_20261209_155344_4d327f
```

---

## 9. Incremental Loading and Reliability

```mermaid
sequenceDiagram
    participant CLI as Pipeline Orchestrator
    participant Meta as metadata.*
    participant WH as staging.* & warehouse.*

    Note over CLI,WH: Successful Incremental Run
    CLI->>Meta: INSERT etl_pipeline_runs (status='running')
    CLI->>WH: BEGIN Transaction
    CLI->>WH: Truncate & Load staging.*
    CLI->>Meta: SELECT last_watermark_ts
    CLI->>WH: Filter source_updated_at >= watermark & UPSERT dims/fact
    CLI->>Meta: UPSERT etl_watermarks = max(source_updated_at)
    CLI->>WH: COMMIT Transaction
    CLI->>Meta: UPDATE etl_pipeline_runs (status='success')

    Note over CLI,WH: Failed Run (Safe Rollback)
    CLI->>Meta: INSERT etl_pipeline_runs (status='running')
    CLI->>WH: BEGIN Transaction
    WH--xCLI: Exception during warehouse load
    CLI->>WH: ROLLBACK (staging, warehouse & watermarks unchanged)
    CLI->>Meta: UPDATE etl_pipeline_runs (status='failed', error_message)
```

- **Boundary Tie-Safety (`>=`)**: Filtering uses `source_updated_at >= last_watermark_ts` so records sharing the exact boundary timestamp are never skipped.
- **Idempotency**: `INSERT ... ON CONFLICT DO UPDATE` ensures re-processing boundary rows updates attributes in place without creating duplicates.
- **Known Limitations**: Timestamp-based watermarks do not detect hard deletes at the source, and late-arriving records with `updated_at` older than the current watermark would be missed. This is batch incremental loading, not full log-based CDC.

---

## 10. Analytics and Business Value

Five analytical SQL scripts in `sql/analytics/` join `warehouse.fact_sales` with `dim_products` and `dim_customers`:

| Query File | Business Question Answered |
|---|---|
| `01_sales_summary.sql` | Overall orders, line items, units sold, gross/net revenue, discounts, and AOV |
| `02_top_products.sql` | Top 10 products ranked by net revenue and units sold |
| `03_category_performance.sql` | Revenue share percentage, order volume, and discounts by category |
| `04_customer_analysis.sql` | Customer lifetime net spend, order frequency, and active date range |
| `05_monthly_sales_trend.sql` | Month-over-month revenue and discount trends via `DATE_TRUNC` |

### Verified Business Metrics (`pipecraft` Warehouse)

| Metric | Verified Result |
|---|---:|
| Total orders | 20 |
| Order items | 50 |
| Units sold | 156 |
| Gross revenue | 9,846.80 |
| Discounts | 485.62 |
| Net revenue | 9,361.18 |
| Average order value | 468.06 |

---

## 11. Technology Stack — Why These Technologies?

| Technology | Version | Purpose in PipeCraft | Why It Was Selected |
|---|---|---|---|
| Python | 3.13.14 | Core ETL language & CLI | Clean modular structure, strong typing, rich data ecosystem |
| Pandas & NumPy | 3.1.2 / 2.5.5 | Cleaning, validation & derivations | Ideal for batch datasets of this scale with expressive vectorized checks |
| PostgreSQL | 16 | Staging, warehouse & metadata DB | Strong ACID transactions, `ON CONFLICT` upserts, FK integrity, analytical SQL |
| SQLAlchemy | 2.1.10 | DB engine & parameterized SQL Core | Safe connection pooling, explicit transaction blocks, dialect-agnostic Core |
| Psycopg 3 | 3.3.10 | PostgreSQL driver (`postgresql+psycopg://`) | Modern PostgreSQL adapter with native Python 3.13 binary wheel support |
| Requests | 2.34.2 | Paginated DummyJSON API client | Simple, reliable HTTP client with timeout and status-code handling |
| python-dotenv | 1.2.4 | `.env` configuration loading | Keeps credentials out of source code and Git |
| Pytest | 8.4.2 | Unit & integration test suite | Clean fixtures, monkeypatching, and parameterized test cases |

**When to scale beyond this stack:** If data volumes grew to tens of millions of rows per batch, distributed processing (**Apache Spark**), workflow scheduling (**Apache Airflow**), event streaming (**Kafka**), or a cloud warehouse (**Snowflake / BigQuery / Redshift**) would become appropriate. Those tools are intentionally not included here to keep PipeCraft lightweight and focused.

---

## 12. Project Structure

```text
pipecraft/
├── .env.example                           # Environment variable template (no secrets)
├── .gitignore                             # Excludes .env, .venv, raw/rejected data, logs
├── pytest.ini                             # Pytest configuration
├── requirements.txt                       # Pinned Python dependencies
├── start.sh                               # macOS/Linux setup & execution script
├── start.bat                              # Windows setup & execution script
├── README.md                              # Project landing page
├── config/
│   ├── __init__.py
│   └── settings.py                        # Dataclass settings loaded from .env
├── data/
│   └── sample/
│       ├── README.md                      # Documentation of intentional data-quality edge cases
│       ├── customers.csv                  # 29 synthetic customer rows
│       └── orders.csv                     # 56 synthetic order line-item rows
├── docs/
│   ├── DATABASE.md                        # Schema, ER diagram, keys & grain
│   ├── DATA_QUALITY.md                    # Validation rules & quarantine details
│   └── ETL_WORKFLOW.md                    # Execution flow & watermark lifecycle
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
│   ├── __init__.py
│   ├── main.py                            # Single-command CLI (`python -m src.main run`)
│   ├── pipeline.py                        # End-to-end ETL orchestrator
│   ├── db/
│   │   ├── __init__.py
│   │   └── connection.py                  # SQLAlchemy engine & connectivity check
│   ├── extract/
│   │   ├── __init__.py
│   │   ├── api_extractor.py               # DummyJSON paginated extractor + raw JSON
│   │   └── csv_extractor.py               # CSV reader + header validation + raw CSV
│   ├── transform/
│   │   ├── __init__.py
│   │   ├── coordinator.py                 # Ordered transform runner & quarantine trigger
│   │   ├── product_transformer.py         # Product cleaning & validation
│   │   ├── customer_transformer.py        # Customer cleaning & validation
│   │   ├── order_transformer.py           # Order validation & FK integrity checks
│   │   ├── validators.py                  # Shared Pandas/NumPy validation helpers
│   │   └── quarantine.py                  # Rejected-record CSV writer
│   ├── load/
│   │   ├── __init__.py
│   │   ├── staging_loader.py              # Truncate & batch-insert staging.*
│   │   ├── warehouse_loader.py            # Upsert dims, resolve keys, upsert fact_sales
│   │   └── metadata_loader.py             # Run logs & watermark persistence
│   └── utils/
│       ├── __init__.py
│       ├── logger.py                      # Console & file logging (`logs/pipecraft.log`)
│       └── sample_data.py                 # Deterministic synthetic CSV generator (seed=42)
└── tests/
    ├── __init__.py
    ├── conftest.py                        # `pipecraft_test` fixtures & DB safety guard
    ├── test_extractors.py                 # Mocked API & CSV extractor tests
    ├── test_transformers.py               # Cleaning, validation & quarantine tests
    └── test_warehouse_and_pipeline.py     # Staging, warehouse, watermark, CLI & rollback tests
```

---

## 13. Prerequisites

- **Python**: `3.13+` (verified on `3.13.14`)
- **PostgreSQL**: `16+` (verified on `16.15`) running locally
- **Git**: For cloning and version control
- **Supported OS**: macOS / Linux (`./start.sh`) and Windows (`start.bat`)
- **Environment Configuration**: Local `.env` created from `.env.example`

---

## 14. Installation and Setup

1. **Clone and enter the repository:**
   ```bash
   git clone <your-repo-url>
   cd pipecraft
   ```

2. **Create and activate a virtual environment, then install dependencies:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate        # macOS/Linux
   # .venv\Scripts\activate         # Windows

   python -m pip install -r requirements.txt
   ```

3. **Configure environment variables:**
   ```bash
   cp .env.example .env
   ```
   Edit `.env` with your local PostgreSQL settings (`DB_HOST`, `DB_PORT`, `DB_NAME`, `TEST_DB_NAME`, `DB_USER`, `DB_PASSWORD`).

4. **Create PostgreSQL databases and apply DDL:**
   ```bash
   psql -d postgres -c "CREATE DATABASE pipecraft;"
   psql -d postgres -c "CREATE DATABASE pipecraft_test;"

   psql -d pipecraft -f sql/ddl/01_create_schemas_and_tables.sql
   psql -d pipecraft -f sql/ddl/02_phase4_safe_migrations.sql

   psql -d pipecraft_test -f sql/ddl/01_create_schemas_and_tables.sql
   psql -d pipecraft_test -f sql/ddl/02_phase4_safe_migrations.sql
   ```

5. **Run the pipeline:**
   ```bash
   python -m src.main run --mode incremental
   ```

---

## 15. Quick Start

Cross-platform startup scripts are provided at the repository root so you can set up and run PipeCraft in one step.

- **macOS / Linux:**
  ```bash
  ./start.sh
  ```
- **Windows:**
  ```bat
  start.bat
  ```

**What the startup scripts do:**
1. Verify Python `3.13+` is available.
2. Create `.venv` if it does not exist and activate it.
3. Install dependencies from `requirements.txt` only when `requirements.txt` changes (tracked via `.venv/.requirements.sha256`).
4. On first run (when `.env` is missing), copy `.env.example` to `.env`, print PostgreSQL setup instructions, and exit safely without launching the pipeline with incomplete credentials.
5. Perform a read-only PostgreSQL connectivity check (`verify_connection()`).
6. Execute `python -m src.main run` (any extra arguments such as `--mode full` are forwarded) and propagate the exit code.

**Manual execution (without startup scripts):**
```bash
source .venv/bin/activate
python -m src.main run --mode incremental
# Or for a full warehouse reload:
python -m src.main run --mode full
```

---

## 16. Running Tests

Integration tests run strictly against `pipecraft_test` and enforce `assert_safe_test_database` in [tests/conftest.py](tests/conftest.py), which aborts if connected to any database other than `pipecraft_test`:

```bash
.venv/bin/pytest
```

All 23 tests (11 extractor unit tests, 5 transformer/quarantine unit tests, and 7 staging/warehouse/watermark/pipeline/CLI integration tests) run without requiring live API access or touching the `pipecraft` development database.

---

## 17. Sample Analytics

Run any analytical query directly against `pipecraft`:

```bash
psql -d pipecraft -f sql/analytics/01_sales_summary.sql
```

**`sql/analytics/01_sales_summary.sql`:**
```sql
SELECT
    COUNT(DISTINCT fs.order_id) AS total_orders,
    COUNT(*) AS total_order_items,
    SUM(fs.quantity) AS total_units_sold,
    ROUND(SUM(fs.quantity * fs.unit_price), 2) AS gross_revenue,
    ROUND(SUM(fs.discount_amount), 2) AS total_discounts,
    ROUND(SUM(fs.net_amount), 2) AS total_net_revenue,
    ROUND(SUM(fs.net_amount) / NULLIF(COUNT(DISTINCT fs.order_id), 0), 2) AS avg_order_value
FROM warehouse.fact_sales AS fs;
```

**`sql/analytics/03_category_performance.sql`:**
```sql
SELECT
    dp.category,
    COUNT(DISTINCT dp.product_key) AS active_products,
    COUNT(DISTINCT fs.order_id) AS total_orders,
    SUM(fs.quantity) AS total_units_sold,
    ROUND(SUM(fs.discount_amount), 2) AS total_discounts,
    ROUND(SUM(fs.net_amount), 2) AS net_revenue,
    ROUND(
        100.0 * SUM(fs.net_amount) / NULLIF(SUM(SUM(fs.net_amount)) OVER (), 0),
        2
    ) AS revenue_share_pct
FROM warehouse.fact_sales AS fs
JOIN warehouse.dim_products AS dp
    ON fs.product_key = dp.product_key
GROUP BY
    dp.category
ORDER BY
    net_revenue DESC;
```

---

## 18. Results and Verification

- **Extraction**: `194 / 194` products from DummyJSON (2 pages), `29` customer rows, `56` order item rows.
- **Transformation & Quarantine**: `194` valid products (`0` rejected), `25` valid customers (`4` rejected), `50` valid order items (`6` rejected).
- **Warehouse Counts (`pipecraft`)**: `194` `dim_products`, `25` `dim_customers`, `50` `fact_sales` across `20` multi-item orders.
- **Idempotency Verification**: Re-running `python -m src.main run --mode incremental` re-processed `4` boundary-tie records (`1` product, `1` customer, `2` order items) via `ON CONFLICT DO UPDATE` with zero duplicate rows created.
- **Analytical Totals**: `20` orders, `50` order items, `156` units sold, `9,846.80` gross revenue, `485.62` discounts, `9,361.18` net revenue, `468.06` average order value.
- **Automated Tests**: `23 passed` via `pytest` against `pipecraft_test`.

---

## 19. Limitations and Future Enhancements

### Current Limitations
- Customer and order datasets are synthetic CSVs generated deterministically (`seed=42`); product data comes from DummyJSON.
- Runs locally against PostgreSQL 16 (no cloud deployment, Spark distributed processing, Airflow orchestration, or Kafka streaming).
- Timestamp-based incremental watermarks do not detect hard deletes at the source and may miss late-arriving records with `updated_at` older than the current watermark.

### Future Enhancements
- Cloud object storage (AWS S3) for raw and curated layers, with AWS Glue / Apache Spark for large-scale processing.
- Workflow orchestration with Apache Airflow and automated alerting / data observability.
- Log-based Change Data Capture (CDC) for hard-delete tracking and late-arriving data handling.
- Schema evolution handling and additional retail data sources (inventory, returns, shipping).

---

## 20. Conclusion

PipeCraft demonstrates core Data Engineering fundamentals in a clean, testable codebase: multi-source batch ingestion (REST API + CSV), raw data preservation, Pandas/NumPy cleaning and multi-reason quarantine, relational star-schema modeling in PostgreSQL, idempotent upserts, watermark-based incremental loading, transactional rollback safety, analytical SQL, and automated Pytest verification.
