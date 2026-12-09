-- ============================================================================
-- PipeCraft 2.0 Rollback 04: Worker Claim Ownership & Monotonic Generation
-- ============================================================================

BEGIN;

DROP INDEX IF EXISTS platform.idx_etl_jobs_claim_lookup;

ALTER TABLE platform.etl_jobs
    DROP COLUMN IF EXISTS claim_generation,
    DROP COLUMN IF EXISTS claim_token;

COMMIT;
