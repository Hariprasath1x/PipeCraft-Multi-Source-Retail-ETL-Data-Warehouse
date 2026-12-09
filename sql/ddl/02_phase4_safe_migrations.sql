-- Phase 4 safe schema migrations (preserves existing tables and data)
-- 1. Track source_updated_at on customer staging/dimension and fact_sales for incremental lineage
-- 2. Track string run_code on metadata.etl_pipeline_runs alongside BIGSERIAL run_id

ALTER TABLE staging.stg_customers
    ADD COLUMN IF NOT EXISTS source_updated_at TIMESTAMPTZ;

ALTER TABLE warehouse.dim_customers
    ADD COLUMN IF NOT EXISTS source_updated_at TIMESTAMPTZ;

ALTER TABLE warehouse.fact_sales
    ADD COLUMN IF NOT EXISTS source_updated_at TIMESTAMPTZ;

ALTER TABLE metadata.etl_pipeline_runs
    ADD COLUMN IF NOT EXISTS run_code VARCHAR(64);
