-- PipeCraft 2.0 Hardened Rollback for 03_platform_and_workspace_isolation.sql
-- Refuses to run if ANY non-default platform or multi-tenant data exists.
-- Never uses DROP SCHEMA ... CASCADE.

BEGIN;

DO $$
BEGIN
    IF (SELECT COUNT(*) FROM platform.users) > 0 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: platform.users is non-empty. Restore from pg_dump backup instead.';
    END IF;

    IF (SELECT COUNT(*) FROM platform.workspaces) <> 1
       OR (
           SELECT COUNT(*) FROM platform.workspaces
           WHERE workspace_id = 1
             AND is_cli_default = TRUE
             AND name = 'Local CLI Default Workspace'
       ) <> 1 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: Expected exactly one CLI default workspace (workspace_id=1). Restore from pg_dump backup instead.';
    END IF;

    IF (SELECT COUNT(*) FROM platform.projects) <> 1
       OR (
           SELECT COUNT(*) FROM platform.projects
           WHERE project_id = 1
             AND workspace_id = 1
             AND name = 'Local CLI Default Project'
             AND deleted_at IS NULL
       ) <> 1 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: Expected exactly one CLI default project (project_id=1, workspace_id=1). Restore from pg_dump backup instead.';
    END IF;

    IF (SELECT COUNT(*) FROM platform.datasets) > 0 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: platform.datasets is non-empty. Restore from pg_dump backup instead.';
    END IF;

    IF (SELECT COUNT(*) FROM platform.pending_uploads) > 0 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: platform.pending_uploads is non-empty. Restore from pg_dump backup instead.';
    END IF;

    IF (SELECT COUNT(*) FROM platform.etl_jobs) > 0 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: platform.etl_jobs is non-empty. Restore from pg_dump backup instead.';
    END IF;

    IF (SELECT COUNT(*) FROM platform.audit_logs) > 0 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: platform.audit_logs is non-empty. Restore from pg_dump backup instead.';
    END IF;

    IF (SELECT COUNT(*) FROM platform.project_execution_locks) > 0 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: Active/lingering rows exist in platform.project_execution_locks. Restore from pg_dump backup instead.';
    END IF;

    IF (SELECT COUNT(*) FROM warehouse.dim_products WHERE workspace_id <> 1 OR project_id <> 1) > 0
       OR (SELECT COUNT(*) FROM warehouse.dim_customers WHERE workspace_id <> 1 OR project_id <> 1) > 0
       OR (SELECT COUNT(*) FROM warehouse.fact_sales WHERE workspace_id <> 1 OR project_id <> 1) > 0
       OR (SELECT COUNT(*) FROM staging.stg_products WHERE workspace_id <> 1 OR project_id <> 1) > 0
       OR (SELECT COUNT(*) FROM staging.stg_customers WHERE workspace_id <> 1 OR project_id <> 1) > 0
       OR (SELECT COUNT(*) FROM staging.stg_orders WHERE workspace_id <> 1 OR project_id <> 1) > 0
       OR (SELECT COUNT(*) FROM metadata.etl_pipeline_runs WHERE workspace_id <> 1 OR project_id <> 1) > 0
       OR (SELECT COUNT(*) FROM metadata.etl_watermarks WHERE workspace_id <> 1 OR project_id <> 1) > 0 THEN
        RAISE EXCEPTION 'ROLLBACK ABORTED: Non-CLI (workspace_id <> 1 or project_id <> 1) data exists in staging/warehouse/metadata. Restore from pg_dump backup instead.';
    END IF;
END $$;

DROP INDEX IF EXISTS warehouse.idx_fact_sales_ws_proj_date;

ALTER TABLE warehouse.fact_sales
    DROP CONSTRAINT IF EXISTS fk_fact_sales_ws_proj_customer,
    DROP CONSTRAINT IF EXISTS fk_fact_sales_ws_proj_product,
    DROP CONSTRAINT IF EXISTS uq_fact_sales_ws_proj_order_item,
    DROP CONSTRAINT IF EXISTS fk_fact_sales_project,
    DROP COLUMN IF EXISTS project_id,
    DROP COLUMN IF EXISTS workspace_id,
    ADD CONSTRAINT uq_fact_sales_order_item UNIQUE (order_id, order_item_id),
    ADD CONSTRAINT fact_sales_product_key_fkey FOREIGN KEY (product_key) REFERENCES warehouse.dim_products(product_key),
    ADD CONSTRAINT fact_sales_customer_key_fkey FOREIGN KEY (customer_key) REFERENCES warehouse.dim_customers(customer_key);

ALTER TABLE warehouse.dim_customers
    DROP CONSTRAINT IF EXISTS uq_dim_customers_ws_proj_key,
    DROP CONSTRAINT IF EXISTS uq_dim_customers_ws_proj_id,
    DROP CONSTRAINT IF EXISTS fk_dim_customers_project,
    DROP COLUMN IF EXISTS project_id,
    DROP COLUMN IF EXISTS workspace_id,
    ADD CONSTRAINT dim_customers_customer_id_key UNIQUE (customer_id);

ALTER TABLE warehouse.dim_products
    DROP CONSTRAINT IF EXISTS uq_dim_products_ws_proj_key,
    DROP CONSTRAINT IF EXISTS uq_dim_products_ws_proj_id,
    DROP CONSTRAINT IF EXISTS fk_dim_products_project,
    DROP COLUMN IF EXISTS project_id,
    DROP COLUMN IF EXISTS workspace_id,
    ADD CONSTRAINT dim_products_product_id_key UNIQUE (product_id);

ALTER TABLE staging.stg_orders
    DROP CONSTRAINT IF EXISTS uq_stg_orders_ws_proj_item,
    DROP CONSTRAINT IF EXISTS fk_stg_orders_project,
    DROP COLUMN IF EXISTS project_id,
    DROP COLUMN IF EXISTS workspace_id;

ALTER TABLE staging.stg_customers
    DROP CONSTRAINT IF EXISTS uq_stg_customers_ws_proj_id,
    DROP CONSTRAINT IF EXISTS fk_stg_customers_project,
    DROP COLUMN IF EXISTS project_id,
    DROP COLUMN IF EXISTS workspace_id;

ALTER TABLE staging.stg_products
    DROP CONSTRAINT IF EXISTS uq_stg_products_ws_proj_id,
    DROP CONSTRAINT IF EXISTS fk_stg_products_project,
    DROP COLUMN IF EXISTS project_id,
    DROP COLUMN IF EXISTS workspace_id;

ALTER TABLE metadata.etl_watermarks
    DROP CONSTRAINT IF EXISTS fk_etl_watermarks_project,
    DROP CONSTRAINT IF EXISTS etl_watermarks_pkey,
    DROP COLUMN IF EXISTS project_id,
    DROP COLUMN IF EXISTS workspace_id,
    ADD CONSTRAINT etl_watermarks_pkey PRIMARY KEY (pipeline_name);

DROP TABLE IF EXISTS platform.etl_jobs;

ALTER TABLE metadata.etl_pipeline_runs
    DROP CONSTRAINT IF EXISTS uq_etl_runs_ws_proj_run,
    DROP CONSTRAINT IF EXISTS fk_etl_runs_project,
    DROP COLUMN IF EXISTS project_id,
    DROP COLUMN IF EXISTS workspace_id;

DROP TABLE IF EXISTS platform.audit_logs;
DROP TABLE IF EXISTS platform.project_execution_locks;
DROP TABLE IF EXISTS platform.datasets;
DROP TABLE IF EXISTS platform.pending_uploads;
DROP TABLE IF EXISTS platform.projects;
DROP TABLE IF EXISTS platform.workspaces;
DROP TABLE IF EXISTS platform.users;

DROP SCHEMA IF EXISTS platform RESTRICT;

COMMIT;
