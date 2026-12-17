-- PipeCraft 2.0 Migration 06: Dataset-Level ETL Execution Scope
-- Additive migration adding dataset_scope to platform.etl_jobs.

BEGIN;

ALTER TABLE platform.etl_jobs
    ADD COLUMN IF NOT EXISTS dataset_scope VARCHAR(32) NOT NULL DEFAULT 'all';

ALTER TABLE platform.etl_jobs
    DROP CONSTRAINT IF EXISTS chk_etl_jobs_dataset_scope;

ALTER TABLE platform.etl_jobs
    ADD CONSTRAINT chk_etl_jobs_dataset_scope
    CHECK (dataset_scope IN ('all', 'products', 'customers', 'orders'));

COMMIT;
