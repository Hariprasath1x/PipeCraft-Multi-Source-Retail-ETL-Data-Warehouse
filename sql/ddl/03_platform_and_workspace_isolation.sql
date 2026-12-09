-- PipeCraft 2.0 Proposed Migration (Phase 2B)
-- Multi-tenant platform schema + workspace/project isolation + fenced execution leases
-- NOTE: Prepared for review in Phase 2B-1. Do NOT execute without explicit approval.

BEGIN;

-- ============================================================================
-- 1. PLATFORM SCHEMA & CORE OWNERSHIP TABLES
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS platform;

CREATE TABLE IF NOT EXISTS platform.users (
    user_id       BIGSERIAL PRIMARY KEY,
    email         VARCHAR(255) NOT NULL UNIQUE,
    password_hash TEXT         NOT NULL,
    full_name     VARCHAR(120) NOT NULL,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS platform.workspaces (
    workspace_id   BIGSERIAL PRIMARY KEY,
    name           VARCHAR(120) NOT NULL,
    owner_user_id  BIGINT       REFERENCES platform.users(user_id),
    is_cli_default BOOLEAN      NOT NULL DEFAULT FALSE,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS platform.projects (
    project_id   BIGSERIAL PRIMARY KEY,
    workspace_id BIGINT       NOT NULL REFERENCES platform.workspaces(workspace_id),
    name         VARCHAR(100) NOT NULL,
    description  VARCHAR(300),
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    deleted_at   TIMESTAMPTZ,
    CONSTRAINT uq_projects_workspace_project UNIQUE (workspace_id, project_id)
);

-- Precondition check & safe seed for default CLI workspace & project (1, 1)
DO $$
DECLARE
    ws_exists BOOLEAN;
    proj_exists BOOLEAN;
BEGIN
    SELECT EXISTS (SELECT 1 FROM platform.workspaces WHERE workspace_id = 1) INTO ws_exists;
    IF ws_exists THEN
        IF NOT EXISTS (
            SELECT 1 FROM platform.workspaces
            WHERE workspace_id = 1
              AND name = 'Local CLI Default Workspace'
              AND owner_user_id IS NULL
              AND is_cli_default = TRUE
        ) THEN
            RAISE EXCEPTION 'MIGRATION ABORTED: Existing workspace_id=1 does not match the expected CLI default workspace.';
        END IF;
    ELSE
        INSERT INTO platform.workspaces (workspace_id, name, owner_user_id, is_cli_default)
        VALUES (1, 'Local CLI Default Workspace', NULL, TRUE);
    END IF;

    SELECT EXISTS (SELECT 1 FROM platform.projects WHERE project_id = 1) INTO proj_exists;
    IF proj_exists THEN
        IF NOT EXISTS (
            SELECT 1 FROM platform.projects
            WHERE project_id = 1
              AND workspace_id = 1
              AND name = 'Local CLI Default Project'
              AND deleted_at IS NULL
        ) THEN
            RAISE EXCEPTION 'MIGRATION ABORTED: Existing project_id=1 does not match the expected CLI default project.';
        END IF;
    ELSE
        INSERT INTO platform.projects (project_id, workspace_id, name, description)
        VALUES (1, 1, 'Local CLI Default Project', 'Default project for PipeCraft CLI executions');
    END IF;
END $$;

SELECT setval(
    pg_get_serial_sequence('platform.workspaces', 'workspace_id'),
    COALESCE((SELECT MAX(workspace_id) FROM platform.workspaces), 1)
);

SELECT setval(
    pg_get_serial_sequence('platform.projects', 'project_id'),
    COALESCE((SELECT MAX(project_id) FROM platform.projects), 1)
);

-- ============================================================================
-- 2. PLATFORM DATASETS, PENDING UPLOADS, LOCKS & AUDIT LOGS
-- ============================================================================

CREATE TABLE IF NOT EXISTS platform.pending_uploads (
    upload_token        VARCHAR(64)  PRIMARY KEY,
    workspace_id        BIGINT       NOT NULL,
    project_id          BIGINT       NOT NULL,
    dataset_type        VARCHAR(32)  NOT NULL CHECK (dataset_type IN ('products', 'customers', 'orders')),
    original_filename   VARCHAR(255) NOT NULL,
    storage_key         TEXT         NOT NULL,
    declared_size_bytes BIGINT       NOT NULL,
    uploaded_size_bytes BIGINT,
    expires_at          TIMESTAMPTZ  NOT NULL,
    created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_pending_uploads_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id)
);

CREATE TABLE IF NOT EXISTS platform.datasets (
    dataset_id             BIGSERIAL PRIMARY KEY,
    workspace_id           BIGINT       NOT NULL,
    project_id             BIGINT       NOT NULL,
    dataset_type           VARCHAR(32)  NOT NULL CHECK (dataset_type IN ('products', 'customers', 'orders')),
    original_filename      VARCHAR(255) NOT NULL,
    storage_key            TEXT         NOT NULL,
    file_size_bytes        BIGINT       NOT NULL,
    row_count              INTEGER      NOT NULL,
    status                 VARCHAR(32)  NOT NULL CHECK (status IN ('pending_upload', 'uploaded', 'mapped', 'invalid')),
    detected_columns_json  JSONB        NOT NULL,
    duplicate_columns_json JSONB        NOT NULL DEFAULT '[]'::jsonb,
    sample_records_json    JSONB        NOT NULL DEFAULT '[]'::jsonb,
    suggested_mapping_json JSONB        NOT NULL DEFAULT '{}'::jsonb,
    column_mapping_json    JSONB        NOT NULL DEFAULT '{}'::jsonb,
    created_at             TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_datasets_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    CONSTRAINT uq_datasets_ws_proj_id UNIQUE (workspace_id, project_id, dataset_id)
);

CREATE TABLE IF NOT EXISTS platform.project_execution_locks (
    project_id    BIGINT      PRIMARY KEY,
    workspace_id  BIGINT      NOT NULL,
    owner_type    VARCHAR(16) NOT NULL CHECK (owner_type IN ('cli', 'worker')),
    owner_token   VARCHAR(64) NOT NULL,
    fencing_token BIGINT      NOT NULL DEFAULT 1,
    acquired_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    heartbeat_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at    TIMESTAMPTZ NOT NULL,
    CONSTRAINT fk_locks_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id)
);

CREATE TABLE IF NOT EXISTS platform.audit_logs (
    audit_id      BIGSERIAL PRIMARY KEY,
    workspace_id  BIGINT       NOT NULL REFERENCES platform.workspaces(workspace_id),
    user_id       BIGINT       REFERENCES platform.users(user_id),
    action        VARCHAR(100) NOT NULL,
    resource_type VARCHAR(64)  NOT NULL,
    resource_id   VARCHAR(64),
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- 3. METADATA TABLES: PROJECT OWNERSHIP & JOB-TO-RUN COMPOSITE INTEGRITY
-- ============================================================================

ALTER TABLE metadata.etl_pipeline_runs
    ADD COLUMN IF NOT EXISTS workspace_id BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS project_id   BIGINT NOT NULL DEFAULT 1;

ALTER TABLE metadata.etl_pipeline_runs
    ADD CONSTRAINT fk_etl_runs_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    ADD CONSTRAINT uq_etl_runs_ws_proj_run
        UNIQUE (workspace_id, project_id, run_id);

CREATE TABLE IF NOT EXISTS platform.etl_jobs (
    job_id              BIGSERIAL PRIMARY KEY,
    workspace_id        BIGINT      NOT NULL,
    project_id          BIGINT      NOT NULL,
    run_id              BIGINT,
    execution_mode      VARCHAR(32) NOT NULL CHECK (execution_mode IN ('full', 'incremental')),
    status              VARCHAR(32) NOT NULL CHECK (status IN ('queued', 'validating', 'extracting', 'transforming', 'loading', 'completed', 'failed')),
    current_stage       VARCHAR(32) NOT NULL DEFAULT 'queued',
    records_processed   INTEGER     NOT NULL DEFAULT 0,
    records_accepted    INTEGER     NOT NULL DEFAULT 0,
    records_rejected    INTEGER     NOT NULL DEFAULT 0,
    error_message       TEXT,
    attempt_count       INTEGER     NOT NULL DEFAULT 0,
    max_attempts        INTEGER     NOT NULL DEFAULT 3,
    worker_heartbeat_at TIMESTAMPTZ,
    started_at          TIMESTAMPTZ,
    finished_at         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_etl_jobs_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    CONSTRAINT fk_etl_jobs_run_same_project
        FOREIGN KEY (workspace_id, project_id, run_id)
        REFERENCES metadata.etl_pipeline_runs (workspace_id, project_id, run_id),
    CONSTRAINT chk_etl_jobs_queued_run
        CHECK ((status = 'queued' AND run_id IS NULL) OR (status <> 'queued' AND run_id IS NOT NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_etl_jobs_one_active_per_project
    ON platform.etl_jobs (project_id)
    WHERE status IN ('queued', 'validating', 'extracting', 'transforming', 'loading');

ALTER TABLE metadata.etl_watermarks
    ADD COLUMN IF NOT EXISTS workspace_id BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS project_id   BIGINT NOT NULL DEFAULT 1;

ALTER TABLE metadata.etl_watermarks
    DROP CONSTRAINT etl_watermarks_pkey,
    ADD CONSTRAINT etl_watermarks_pkey PRIMARY KEY (workspace_id, project_id, pipeline_name),
    ADD CONSTRAINT fk_etl_watermarks_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id);

-- ============================================================================
-- 4. STAGING TABLES: WORKSPACE/PROJECT OWNERSHIP & NATURAL-KEY UNIQUENESS
-- ============================================================================

ALTER TABLE staging.stg_products
    ADD COLUMN IF NOT EXISTS workspace_id BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS project_id   BIGINT NOT NULL DEFAULT 1;

ALTER TABLE staging.stg_products
    ADD CONSTRAINT fk_stg_products_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    ADD CONSTRAINT uq_stg_products_ws_proj_id
        UNIQUE (workspace_id, project_id, product_id);

ALTER TABLE staging.stg_customers
    ADD COLUMN IF NOT EXISTS workspace_id BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS project_id   BIGINT NOT NULL DEFAULT 1;

ALTER TABLE staging.stg_customers
    ADD CONSTRAINT fk_stg_customers_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    ADD CONSTRAINT uq_stg_customers_ws_proj_id
        UNIQUE (workspace_id, project_id, customer_id);

ALTER TABLE staging.stg_orders
    ADD COLUMN IF NOT EXISTS workspace_id BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS project_id   BIGINT NOT NULL DEFAULT 1;

ALTER TABLE staging.stg_orders
    ADD CONSTRAINT fk_stg_orders_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    ADD CONSTRAINT uq_stg_orders_ws_proj_item
        UNIQUE (workspace_id, project_id, order_id, order_item_id);

-- ============================================================================
-- 5. WAREHOUSE STAR SCHEMA: COMPOSITE UNIQUENESS & COMPOSITE FOREIGN KEYS
-- ============================================================================

ALTER TABLE warehouse.dim_products
    ADD COLUMN IF NOT EXISTS workspace_id BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS project_id   BIGINT NOT NULL DEFAULT 1;

ALTER TABLE warehouse.dim_products
    DROP CONSTRAINT dim_products_product_id_key,
    ADD CONSTRAINT fk_dim_products_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    ADD CONSTRAINT uq_dim_products_ws_proj_id
        UNIQUE (workspace_id, project_id, product_id),
    ADD CONSTRAINT uq_dim_products_ws_proj_key
        UNIQUE (workspace_id, project_id, product_key);

ALTER TABLE warehouse.dim_customers
    ADD COLUMN IF NOT EXISTS workspace_id BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS project_id   BIGINT NOT NULL DEFAULT 1;

ALTER TABLE warehouse.dim_customers
    DROP CONSTRAINT dim_customers_customer_id_key,
    ADD CONSTRAINT fk_dim_customers_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    ADD CONSTRAINT uq_dim_customers_ws_proj_id
        UNIQUE (workspace_id, project_id, customer_id),
    ADD CONSTRAINT uq_dim_customers_ws_proj_key
        UNIQUE (workspace_id, project_id, customer_key);

ALTER TABLE warehouse.fact_sales
    ADD COLUMN IF NOT EXISTS workspace_id BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS project_id   BIGINT NOT NULL DEFAULT 1;

ALTER TABLE warehouse.fact_sales
    DROP CONSTRAINT uq_fact_sales_order_item,
    DROP CONSTRAINT fact_sales_product_key_fkey,
    DROP CONSTRAINT fact_sales_customer_key_fkey,
    ADD CONSTRAINT fk_fact_sales_project
        FOREIGN KEY (workspace_id, project_id)
        REFERENCES platform.projects (workspace_id, project_id),
    ADD CONSTRAINT uq_fact_sales_ws_proj_order_item
        UNIQUE (workspace_id, project_id, order_id, order_item_id),
    ADD CONSTRAINT fk_fact_sales_ws_proj_product
        FOREIGN KEY (workspace_id, project_id, product_key)
        REFERENCES warehouse.dim_products (workspace_id, project_id, product_key)
        MATCH FULL,
    ADD CONSTRAINT fk_fact_sales_ws_proj_customer
        FOREIGN KEY (workspace_id, project_id, customer_key)
        REFERENCES warehouse.dim_customers (workspace_id, project_id, customer_key)
        MATCH FULL;

CREATE INDEX IF NOT EXISTS idx_fact_sales_ws_proj_date
    ON warehouse.fact_sales (workspace_id, project_id, order_date);

COMMIT;
