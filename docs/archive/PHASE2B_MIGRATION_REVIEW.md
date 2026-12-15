# PipeCraft Phase 2B-1 — Database Migration Review (Hardened)

**Status**: Proposed SQL prepared and hardened for review (`sql/ddl/03_platform_and_workspace_isolation.sql` and `03_rollback_platform_and_workspace_isolation.sql`). **Not executed.**

---

## 1. Existing Tables & Constraints Affected

| Table | Existing Constraint / Issue (Verified via `pg_constraint`) | Proposed Phase 2B Change |
|---|---|---|
| `metadata.etl_pipeline_runs` | `etl_pipeline_runs_pkey (run_id)`; no tenant/project columns | Add `workspace_id`, `project_id` (`NOT NULL DEFAULT 1`), `fk_etl_runs_project`, `uq_etl_runs_ws_proj_run` |
| `metadata.etl_watermarks` | `etl_watermarks_pkey (pipeline_name)` (global PK) | Add `workspace_id`, `project_id`, replace PK with `(workspace_id, project_id, pipeline_name)` + `fk_etl_watermarks_project` |
| `staging.stg_products` | No PK, no unique constraint, no project FK | Add `workspace_id`, `project_id`, `fk_stg_products_project`, `uq_stg_products_ws_proj_id` |
| `staging.stg_customers` | No PK, no unique constraint, no project FK | Add `workspace_id`, `project_id`, `fk_stg_customers_project`, `uq_stg_customers_ws_proj_id` |
| `staging.stg_orders` | No PK, no unique constraint, no project FK | Add `workspace_id`, `project_id`, `fk_stg_orders_project`, `uq_stg_orders_ws_proj_item` |
| `warehouse.dim_products` | Global `dim_products_product_id_key UNIQUE (product_id)` | Replace with `(workspace_id, project_id, product_id)` + `uq_dim_products_ws_proj_key (workspace_id, project_id, product_key)` |
| `warehouse.dim_customers` | Global `dim_customers_customer_id_key UNIQUE (customer_id)` | Replace with `(workspace_id, project_id, customer_id)` + `uq_dim_customers_ws_proj_key (workspace_id, project_id, customer_key)` |
| `warehouse.fact_sales` | Global `uq_fact_sales_order_item` + `fact_sales_product_key_fkey` + `fact_sales_customer_key_fkey` | Replace with `(workspace_id, project_id, order_id, order_item_id)` + composite FKs `(workspace_id, project_id, product_key)` and `(workspace_id, project_id, customer_key)` |

---

## 2. Migration Preconditions & Assumptions

### Preconditions Enforced in `03_platform_and_workspace_isolation.sql`
- **Strict CLI Default Seed Validation**: Checks whether `workspace_id = 1` or `project_id = 1` already exist. If present, validates that they match `'Local CLI Default Workspace'` (`owner_user_id IS NULL, is_cli_default = TRUE`) and `'Local CLI Default Project'` (`workspace_id = 1, deleted_at IS NULL`), aborting with `RAISE EXCEPTION` if unexpected records exist rather than masking them with `ON CONFLICT DO NOTHING`.
- **Job-to-Run Lifecycle Constraint**: `chk_etl_jobs_queued_run` enforces `((status = 'queued' AND run_id IS NULL) OR (status <> 'queued' AND run_id IS NOT NULL))`, guaranteeing every non-queued job references a valid `metadata.etl_pipeline_runs` row in the same `(workspace_id, project_id)`.
- **Existing Data Preservation**: `ADD COLUMN ... NOT NULL DEFAULT 1` backfills all existing CLI rows in `staging.*`, `warehouse.*`, and `metadata.*` atomically without data loss.
- **Sequence Sync**: `setval(pg_get_serial_sequence(...), MAX(...))` advances `platform.workspaces_workspace_id_seq` and `platform.projects_project_id_seq` to `>= 1` so subsequent web registrations start at ID `2`.
- **Composite FK Null Handling**: Verified via `\d warehouse.fact_sales` on live `pipecraft` that `product_key` and `customer_key` are already `NOT NULL`. Both `fk_fact_sales_ws_proj_product` and `fk_fact_sales_ws_proj_customer` also specify `MATCH FULL` explicitly alongside `NOT NULL` `(workspace_id, project_id)` to prevent any future `MATCH SIMPLE` bypass. Every project-owned table also retains a dedicated `NOT NULL` FK on `(workspace_id, project_id)` to `platform.projects`.

### Verified vs. Unverified Assumptions
- **Verified against live `pipecraft`**: Existing constraint names (`etl_watermarks_pkey`, `dim_products_product_id_key`, `dim_customers_customer_id_key`, `uq_fact_sales_order_item`, `fact_sales_product_key_fkey`, `fact_sales_customer_key_fkey`) were verified via `pg_constraint`.
- **Unverified without migration execution**: Exact runtime lock duration on `ALTER TABLE` (expected `< 100ms` given current row counts of 194 / 25 / 50) and `pg_dump` restore timing on target RDS instances.

---

## 3. Immediate Breakage & Coordinated Deployment Order

Running `03_platform_and_workspace_isolation.sql` **without** updating the Python loaders in lockstep will immediately break existing CLI & test operations:

| Operation / File | Exact Failure After Migration |
|---|---|
| `src/load/staging_loader.py` (`TRUNCATE TABLE`) | Global `TRUNCATE` would wipe all workspaces' staging rows; must become `DELETE FROM staging.stg_* WHERE workspace_id = :ws AND project_id = :proj`. |
| `src/load/warehouse_loader.py` (`upsert_dim_products`, `upsert_dim_customers`) | `ON CONFLICT (product_id)` / `ON CONFLICT (customer_id)` will fail immediately because `dim_products_product_id_key` and `dim_customers_customer_id_key` are replaced by `(workspace_id, project_id, ...)`. |
| `src/load/warehouse_loader.py` (`upsert_fact_sales`) | `ON CONFLICT ON CONSTRAINT uq_fact_sales_order_item` will fail immediately because the constraint is renamed to `uq_fact_sales_ws_proj_order_item`. |
| `src/load/warehouse_loader.py` (`_resolve_surrogate_keys`) | Queries `dim_products` / `dim_customers` without `workspace_id, project_id` filter. |
| `src/load/metadata_loader.py` (`upsert_watermark`) | `ON CONFLICT (pipeline_name)` will fail immediately because `etl_watermarks_pkey` becomes `(workspace_id, project_id, pipeline_name)`. |
| `src/load/metadata_loader.py` (`start_pipeline_run`) | Does not pass explicit `(workspace_id, project_id)` (relies on `DEFAULT 1` until updated). |
| `tests/conftest.py` (`reset_test_database`) | `TRUNCATE ... RESTART IDENTITY CASCADE` wipes seeded `(1, 1)` CLI workspace/project unless `reset_test_database()` re-seeds `(1, 1)` and syncs sequences. |

### Exact Coordinated Deployment Order (Phase 2B-2)
1. **Take backups**: `pg_dump -Fc -d pipecraft -f backups/pipecraft_pre_v2.dump` and `pg_dump -Fc -d pipecraft_test -f backups/pipecraft_test_pre_v2.dump`.
2. **Stop active CLI / API processes** so no in-flight run hits mid-migration constraint changes.
3. **Migrate `pipecraft_test` first**: Apply `03_platform_and_workspace_isolation.sql` to `pipecraft_test`.
4. **Update loaders & test fixture in lockstep**: Update `staging_loader.py`, `warehouse_loader.py`, `metadata_loader.py`, and `tests/conftest.py` to pass `(workspace_id, project_id)` (defaulting to `(1, 1)` for CLI), then run `.venv/bin/pytest` to verify all tests pass against `pipecraft_test`.
5. **Migrate `pipecraft`**: Apply `03_platform_and_workspace_isolation.sql` to `pipecraft`, run forward validation queries (`COUNT(*)` under `(1, 1)`), and verify `.venv/bin/python -m src.main run --mode incremental`.
6. **Activate PostgreSQL platform repository**: Implement `SqlAlchemyPlatformRepository` and switch `PLATFORM_PERSISTENCE=postgres`.

---

## 4. Hardened Rollback & Backup/Restore Procedure

- **Hardened `03_rollback_platform_and_workspace_isolation.sql`**:
  - Explicitly verifies `platform.users`, `platform.datasets`, `platform.pending_uploads`, `platform.etl_jobs`, `platform.audit_logs`, and `platform.project_execution_locks` are all **empty**.
  - Requires **exactly one** workspace (`workspace_id = 1, is_cli_default = TRUE, name = 'Local CLI Default Workspace'`) and **exactly one** project (`project_id = 1, workspace_id = 1, name = 'Local CLI Default Project', deleted_at IS NULL`), aborting if either is missing or inconsistent.
  - Verifies no `staging.*`, `warehouse.*`, or `metadata.*` rows exist with `workspace_id <> 1 OR project_id <> 1`.
  - Drops each `platform.*` table explicitly in reverse dependency order and uses **`DROP SCHEMA IF EXISTS platform RESTRICT;`** (never `CASCADE`).
- **Backup Restore (when multi-tenant data exists)**:
  ```bash
  pg_restore --clean --if-exists -d pipecraft backups/pipecraft_pre_v2.dump
  ```

---

## 5. Remaining Risks
- **Lockstep Cutover**: Because PostgreSQL `ON CONFLICT` targets must match exact unique constraint/index names, migration execution and loader updates must happen in the same coordinated maintenance step.
- **Test Isolation**: `tests/conftest.py` must re-seed `(workspace_id=1, project_id=1)` after every `TRUNCATE ... CASCADE` reset.
