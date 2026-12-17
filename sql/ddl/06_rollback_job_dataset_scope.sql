-- PipeCraft 2.0 Rollback 06: Dataset-Level ETL Execution Scope

BEGIN;

ALTER TABLE platform.etl_jobs
    DROP CONSTRAINT IF EXISTS chk_etl_jobs_dataset_scope;

ALTER TABLE platform.etl_jobs
    DROP COLUMN IF EXISTS dataset_scope;

COMMIT;
