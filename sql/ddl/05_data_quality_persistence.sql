-- ============================================================================
-- PipeCraft 2.0 Migration 05: Persistent Data Quality & Rejected Records
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS platform.etl_run_source_quality (
    quality_id              BIGSERIAL PRIMARY KEY,
    workspace_id            BIGINT      NOT NULL,
    project_id              BIGINT      NOT NULL,
    run_id                  BIGINT      NOT NULL,
    job_id                  BIGINT      REFERENCES platform.etl_jobs(job_id),
    source_name             VARCHAR(32) NOT NULL CHECK (source_name IN ('products', 'customers', 'orders')),
    input_count             INTEGER     NOT NULL DEFAULT 0 CHECK (input_count >= 0),
    valid_count             INTEGER     NOT NULL DEFAULT 0 CHECK (valid_count >= 0),
    rejected_count          INTEGER     NOT NULL DEFAULT 0 CHECK (rejected_count >= 0),
    rejection_summary_json  JSONB       NOT NULL DEFAULT '{}'::jsonb,
    quarantine_storage_key  TEXT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_quality_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    CONSTRAINT fk_quality_run_same_project
        FOREIGN KEY (workspace_id, project_id, run_id)
        REFERENCES metadata.etl_pipeline_runs (workspace_id, project_id, run_id),
    CONSTRAINT uq_quality_ws_proj_run_source
        UNIQUE (workspace_id, project_id, run_id, source_name)
);

CREATE INDEX IF NOT EXISTS idx_quality_ws_proj_run
    ON platform.etl_run_source_quality (workspace_id, project_id, run_id DESC);

CREATE TABLE IF NOT EXISTS platform.etl_rejected_records (
    rejected_id             BIGSERIAL PRIMARY KEY,
    workspace_id            BIGINT      NOT NULL,
    project_id              BIGINT      NOT NULL,
    run_id                  BIGINT      NOT NULL,
    source_name             VARCHAR(32) NOT NULL CHECK (source_name IN ('products', 'customers', 'orders')),
    row_number              INTEGER     NOT NULL CHECK (row_number >= 1),
    raw_record_json         JSONB       NOT NULL,
    rejection_reasons_json  JSONB       NOT NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_rejected_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    CONSTRAINT fk_rejected_run_same_project
        FOREIGN KEY (workspace_id, project_id, run_id)
        REFERENCES metadata.etl_pipeline_runs (workspace_id, project_id, run_id),
    CONSTRAINT uq_rejected_ws_proj_run_source_row
        UNIQUE (workspace_id, project_id, run_id, source_name, row_number)
);

CREATE INDEX IF NOT EXISTS idx_rejected_ws_proj_run_source
    ON platform.etl_rejected_records (workspace_id, project_id, run_id, source_name, row_number);

COMMIT;
