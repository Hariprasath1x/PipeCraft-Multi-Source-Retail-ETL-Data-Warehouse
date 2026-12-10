-- ============================================================================
-- PipeCraft 2.0 Rollback 05: Persistent Data Quality & Rejected Records
-- ============================================================================

BEGIN;

DROP INDEX IF EXISTS platform.idx_rejected_ws_proj_run_source;
DROP TABLE IF EXISTS platform.etl_rejected_records RESTRICT;

DROP INDEX IF EXISTS platform.idx_quality_ws_proj_run;
DROP TABLE IF EXISTS platform.etl_run_source_quality RESTRICT;

COMMIT;
