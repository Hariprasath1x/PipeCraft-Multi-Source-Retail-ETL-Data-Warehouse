-- ============================================================================
-- PipeCraft 2.0 Migration 04: Worker Claim Ownership & Monotonic Generation
-- Target: platform.etl_jobs
-- ============================================================================

BEGIN;

ALTER TABLE platform.etl_jobs
    ADD COLUMN IF NOT EXISTS claim_token      VARCHAR(64),
    ADD COLUMN IF NOT EXISTS claim_generation BIGINT NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_etl_jobs_claim_lookup
    ON platform.etl_jobs (status, worker_heartbeat_at, created_at, job_id);

COMMIT;
