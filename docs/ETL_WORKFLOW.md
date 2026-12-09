# PipeCraft ETL Workflow

## 1. End-to-End Execution Flow

```mermaid
flowchart TD
    Start["CLI: python -m src.main run --mode incremental"] --> InitRun["Create run_code & insert 'running'<br/>in metadata.etl_pipeline_runs"]
    InitRun --> Extract["Extract API & CSVs<br/>Save raw snapshots to data/raw/"]
    Extract --> Transform["Transform & Validate in Order:<br/>1. Products -> 2. Customers -> 3. Orders"]
    Transform --> Quarantine["Write rejected rows to<br/>data/rejected/&lt;run_id&gt;/"]
    Transform --> BeginTx["BEGIN PostgreSQL Transaction"]

    BeginTx --> Stage["Truncate & batch-insert staging.*"]
    Stage --> WatermarkRead["Read metadata.etl_watermarks<br/>(if mode=incremental)"]
    WatermarkRead --> Filter["Filter >= watermark (tie-safe)"]
    Filter --> UpsertDims["Upsert dim_products & dim_customers"]
    UpsertDims --> ResolveKeys["Resolve natural IDs to surrogate keys"]
    ResolveKeys --> UpsertFact["Upsert fact_sales on (order_id, order_item_id)"]
    UpsertFact --> UpdateWM["Advance metadata.etl_watermarks"]
    UpdateWM --> CommitTx["COMMIT Transaction"]

    CommitTx --> MarkSuccess["Update etl_pipeline_runs: status='success'"]

    BeginTx -.->|Any Exception| RollbackTx["ROLLBACK Data Transaction<br/>(Watermarks & Warehouse untouched)"]
    RollbackTx --> MarkFailed["Update etl_pipeline_runs: status='failed'"]
```

## 2. Step-by-Step Breakdown

1. **Extraction & Raw Preservation** (`src/extract/api_extractor.py`, `src/extract/csv_extractor.py`):
   - Fetches all DummyJSON products via `limit`/`skip` pagination with configurable timeouts.
   - Reads `customers.csv` and `orders.csv`, validating required headers without mutating values.
   - Writes immutable timestamped snapshots (`products_*.json`, `customers_*.csv`, `orders_*.csv`) to `data/raw/`.
2. **Ordered Transformation & Quarantine** (`src/transform/coordinator.py`):
   - Transforms `products` first, then `customers`, then `orders` (passing valid `product_id` and `customer_id` sets for referential integrity).
   - Writes rejected records with original values and `rejection_reasons` to `data/rejected/<run_id>/`.
3. **Staging Load** (`src/load/staging_loader.py`):
   - Truncates `staging.stg_products`, `staging.stg_customers`, and `staging.stg_orders` and batch-inserts validated DataFrames.
4. **Dimension Upserts & Surrogate Key Resolution** (`src/load/warehouse_loader.py`):
   - Upserts `dim_products` on `product_id` and `dim_customers` on `customer_id`.
   - Queries the generated `product_key` and `customer_key` values and maps them onto order line items. Raises `WarehouseLoadError` if any key cannot be resolved.
5. **Fact Loading** (`src/load/warehouse_loader.py`):
   - Upserts `fact_sales` using `ON CONFLICT ON CONSTRAINT uq_fact_sales_order_item DO UPDATE`, preserving multi-item orders.

## 3. Watermarks, Idempotency & Failure Handling

- **Why watermarks advance only after warehouse commit**: If a watermark were updated before `fact_sales` finished loading and a failure occurred, the next incremental run would skip the failed batch. Updating `metadata.etl_watermarks` at the end of the same transaction as the warehouse upserts guarantees that a rolled-back run never advances its watermark.
- **Tie-safe incremental filtering**: Filtering uses `source_updated_at >= last_watermark_ts` so records sharing the exact boundary timestamp are not missed. Because warehouse upserts are idempotent (`ON CONFLICT DO UPDATE`), re-processing boundary rows produces zero duplicates.
- **Isolated run metadata**: `start_pipeline_run` and `complete_pipeline_run` execute in separate short transactions so `status='failed'` and `error_message` are persisted even when the main staging/warehouse transaction rolls back.
