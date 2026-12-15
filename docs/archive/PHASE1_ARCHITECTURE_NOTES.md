# PipeCraft 2.0 — Phase 1 Architecture Clarification Notes (Refined)

This technical design note resolves database-enforced project ownership, job-to-run integrity, project-level execution locking, safe worker retry/recovery, and migration safety prior to Phase 2 (Backend Foundation) and Phase 3 (ETL Integration).

---

## 1. Database-Enforced Project Ownership

### Hierarchy & Root Uniqueness
- `platform.workspaces` (`workspace_id BIGSERIAL PRIMARY KEY`, `owner_user_id BIGINT REFERENCES platform.users(user_id)`).
- `platform.projects` (`project_id BIGSERIAL PRIMARY KEY`, `workspace_id BIGINT NOT NULL REFERENCES platform.workspaces(workspace_id)`):
  - Add **`CONSTRAINT uq_projects_workspace_project UNIQUE (workspace_id, project_id)`**.

### Project-Owned Tables & Composite Foreign Keys
Every project-scoped table carries `workspace_id BIGINT NOT NULL DEFAULT 1` and `project_id BIGINT NOT NULL DEFAULT 1` with a composite foreign key to `platform.projects(workspace_id, project_id)`:

| Schema & Table | Composite Ownership FK | Additional Isolation Constraints |
|---|---|---|
| `platform.datasets` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `UNIQUE (workspace_id, project_id, dataset_id)` |
| `platform.etl_jobs` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | Partial unique index `uq_etl_jobs_one_active_per_project` |
| `platform.project_execution_locks` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `PRIMARY KEY (project_id)` |
| `metadata.etl_pipeline_runs` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `CONSTRAINT uq_etl_runs_ws_proj_run UNIQUE (workspace_id, project_id, run_id)` |
| `metadata.etl_watermarks` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `PRIMARY KEY (workspace_id, project_id, pipeline_name)` |
| `staging.stg_products` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `UNIQUE (workspace_id, project_id, product_id)` |
| `staging.stg_customers` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `UNIQUE (workspace_id, project_id, customer_id)` |
| `staging.stg_orders` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `UNIQUE (workspace_id, project_id, order_id, order_item_id)` |
| `warehouse.dim_products` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `UNIQUE (workspace_id, project_id, product_id)` and `UNIQUE (workspace_id, project_id, product_key)` |
| `warehouse.dim_customers` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `UNIQUE (workspace_id, project_id, customer_id)` and `UNIQUE (workspace_id, project_id, customer_key)` |
| `warehouse.fact_sales` | `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)` | `UNIQUE (workspace_id, project_id, order_id, order_item_id)` + composite dimension FKs |

### Dimension & Fact Cross-Project Prevention
- `warehouse.fact_sales` replaces single-column `product_key` / `customer_key` FKs with composite FKs:
  - `FOREIGN KEY (workspace_id, project_id, product_key) REFERENCES warehouse.dim_products (workspace_id, project_id, product_key)`
  - `FOREIGN KEY (workspace_id, project_id, customer_key) REFERENCES warehouse.dim_customers (workspace_id, project_id, customer_key)`
- This guarantees at the PostgreSQL engine level that a fact row can never reference a dimension row from another workspace or another project.

### Staging-Table Isolation
- Currently (`sql/ddl/01_create_schemas_and_tables.sql`), `staging.stg_products`, `stg_customers`, and `stg_orders` have no primary keys, unique constraints, or FKs, and `src/load/staging_loader.py` executes global `TRUNCATE TABLE`.
- Phase 3 will:
  1. Add `workspace_id`, `project_id`, composite project FKs, and composite natural-key unique constraints on all three staging tables.
  2. Replace `TRUNCATE TABLE` in `staging_loader.py` with `DELETE FROM staging.stg_* WHERE workspace_id = :ws AND project_id = :proj`.

### Nullable Foreign-Key Safeguard
- In PostgreSQL, a composite FK using default `MATCH SIMPLE` skips validation whenever **any** column in the tuple is `NULL`.
- Therefore, `(workspace_id, project_id)` must **never** rely solely on a nullable composite FK (such as `(workspace_id, project_id, run_id)`). Every table keeps a **separate `NOT NULL` FK** on `(workspace_id, project_id)` to `platform.projects(workspace_id, project_id)`, ensuring a `NULL` `run_id` cannot bypass project ownership.

---

## 2. ETL Job-to-Run Integrity

To guarantee `platform.etl_jobs.run_id` can only reference an ETL run in the **same** workspace and project:

1. Add `workspace_id` and `project_id` (`NOT NULL DEFAULT 1`) to `metadata.etl_pipeline_runs`, plus:
   - `CONSTRAINT uq_etl_runs_ws_proj_run UNIQUE (workspace_id, project_id, run_id)`
2. On `platform.etl_jobs`:
   - `workspace_id BIGINT NOT NULL`, `project_id BIGINT NOT NULL` with `FOREIGN KEY (workspace_id, project_id) REFERENCES platform.projects (workspace_id, project_id)`
   - `run_id BIGINT NULL`
   - `CONSTRAINT fk_etl_jobs_run_same_project FOREIGN KEY (workspace_id, project_id, run_id) REFERENCES metadata.etl_pipeline_runs (workspace_id, project_id, run_id)`
   - `CHECK ((status = 'queued' AND run_id IS NULL) OR (status <> 'queued'))`
3. **Migration Order**:
   1. Create `platform.users`, `platform.workspaces`, `platform.projects` (`uq_projects_workspace_project`).
   2. Seed CLI default `(workspace_id=1, project_id=1)` and sync sequences.
   3. Alter `metadata.etl_pipeline_runs` to add `(workspace_id, project_id)` + `fk_runs_project` + `uq_etl_runs_ws_proj_run`.
   4. Create `platform.etl_jobs` referencing both `platform.projects` and `metadata.etl_pipeline_runs`.

---

## 3. Project-Level Execution Locking (CLI & Web Worker)

Execution must be serialized per `project_id` from the **start of execution** (including watermark reads and extraction), not only during the final load transaction.

### Comparison of Approaches

| Mechanism | Pros | Cons |
|---|---|---|
| **Transaction-scoped advisory lock** (`pg_advisory_xact_lock`) | Auto-released on commit/rollback | Only protects a single transaction; holding one open during API/S3 extraction causes long-running idle-in-transaction connections |
| **Session-level advisory lock** (`pg_try_advisory_lock`) | Auto-released by PostgreSQL on process crash/disconnect | Fails silently or leaks across PgBouncer/transaction poolers; no visibility into whether CLI or worker owns it |
| **Execution Lease Table** (`platform.project_execution_locks`) | Works across any pooler/connection lifecycle; does not hold open transactions during extraction; records `owner_type` (`cli` \| `worker`), `owner_token`, `acquired_at`, `heartbeat_at`, `expires_at` | Requires explicit release in `finally` and lease-expiry handling on crash |

### Recommended Approach: Fenced Execution Lease (`platform.project_execution_locks`)
- Both **CLI** (`src/main.py` → shared ETL service) and **Web Worker** (`backend/worker/runner.py`) use the exact same lease helpers (`acquire_project_lease`, `renew_project_lease`, `assert_lease_held_in_tx`, `release_project_lease`) before reading watermarks or extracting data.
- `platform.project_execution_locks` includes a **monotonically increasing `fencing_token BIGINT NOT NULL DEFAULT 1`** per `project_id`:
  ```sql
  INSERT INTO platform.project_execution_locks (
      project_id, workspace_id, owner_type, owner_token, fencing_token, acquired_at, heartbeat_at, expires_at
  )
  VALUES (:proj, :ws, :owner_type, :token, 1, NOW(), NOW(), NOW() + INTERVAL '5 minutes')
  ON CONFLICT (project_id) DO UPDATE
  SET owner_type    = EXCLUDED.owner_type,
      owner_token   = EXCLUDED.owner_token,
      fencing_token = platform.project_execution_locks.fencing_token + 1,
      acquired_at   = NOW(),
      heartbeat_at  = NOW(),
      expires_at    = NOW() + INTERVAL '5 minutes'
  WHERE platform.project_execution_locks.expires_at < NOW()
  RETURNING project_id, fencing_token;
  ```
- **Lease Renewal During Long-Running Stages**: Both CLI and worker renew the lease at every stage transition (and via a lightweight heartbeat interval during long stages) using:
  ```sql
  UPDATE platform.project_execution_locks
  SET heartbeat_at = NOW(),
      expires_at   = NOW() + INTERVAL '5 minutes'
  WHERE project_id    = :proj
    AND owner_token   = :token
    AND fencing_token = :fencing_token
  RETURNING fencing_token;
  ```
  If `0` rows are returned, the lease was reassigned after expiry and the runner aborts immediately.
- **Preventing Stale Workers from Committing (Fencing Verification)**:
  Inside the PostgreSQL load transaction (`BEGIN;`), **before** any staging delete, dimension/fact upsert, or watermark update, the runner executes:
  ```sql
  SELECT 1
  FROM platform.project_execution_locks
  WHERE project_id    = :proj
    AND owner_token   = :token
    AND fencing_token = :fencing_token
    AND expires_at    > NOW()
  FOR SHARE;
  ```
  - If a paused/stale worker wakes up after another worker acquired the lease (`fencing_token` incremented), this check returns `0` rows and the stale worker immediately rolls back without touching `staging.*`, `warehouse.*`, or `metadata.*`.
  - Holding `FOR SHARE` on the lock row until `COMMIT` blocks any concurrent `ON CONFLICT DO UPDATE` on that lock row until the active load transaction finishes.
- **Owner-Token Validation & Release**: On failure rollback or normal completion, release verifies both `owner_token` and `fencing_token`:
  `DELETE FROM platform.project_execution_locks WHERE project_id = :proj AND owner_token = :token AND fencing_token = :fencing_token;`

---

## 4. Atomic ETL Completion & Recovery Lifecycle

### Exact Transaction Boundaries
Because `staging`, `warehouse`, `metadata`, and `platform` reside in the same PostgreSQL database, completion is made **atomically consistent** across all four schemas:

1. **TX 1 — Pre-Execution Registration (Short Committed TX)**:
   - Acquire fenced lease in `platform.project_execution_locks`.
   - Insert `status = 'running'` in `metadata.etl_pipeline_runs` and (for web jobs) link `platform.etl_jobs.run_id = run_id`.
2. **Extraction & Transformation (Outside DB Write TX)**:
   - Read `metadata.etl_watermarks` (read-only), extract API/CSV inputs, run Pandas/NumPy transformations, and write rejected rows to quarantine storage. Renew lease heartbeat between stages.
3. **TX 2 — Atomic Load & Completion (Single PostgreSQL Transaction)**:
   - `assert_lease_held_in_tx(conn, project_id, owner_token, fencing_token)` (`SELECT ... FOR SHARE`).
   - `DELETE` + batch `INSERT` into `staging.stg_*` (scoped by `workspace_id, project_id`).
   - `UPSERT` `warehouse.dim_products`, `warehouse.dim_customers`, resolve surrogate keys, `UPSERT` `warehouse.fact_sales`.
   - `UPSERT` `metadata.etl_watermarks`.
   - `UPDATE metadata.etl_pipeline_runs SET status = 'success', finished_at = NOW(), ...`.
   - If `job_id IS NOT NULL`: `UPDATE platform.etl_jobs SET status = 'completed', current_stage = 'completed', finished_at = NOW(), ...`.
   - `DELETE FROM platform.project_execution_locks WHERE project_id = :proj AND owner_token = :token AND fencing_token = :fencing_token`.
   - **`COMMIT`** — warehouse data, watermarks, run status, job completion, and lease release commit atomically.
4. **TX 3 — Failure Recording (Short Committed TX on Exception)**:
   - TX 2 rolls back completely (warehouse, staging, and watermarks unchanged).
   - Update `metadata.etl_pipeline_runs.status = 'failed'`, update `platform.etl_jobs` (if web job) to `'failed'`, and release the lease if still owned by `(owner_token, fencing_token)`.

### How Recovery Distinguishes Failure Cases
1. **Crash before TX 2 commits** (during extraction, transformation, or mid-load):
   - PostgreSQL rolls back TX 2 automatically. `etl_pipeline_runs.status` remains `'running'` and `etl_jobs.status` remains active with an expired lease/heartbeat.
   - **Rule**: Recovery **never** infers completion by inspecting whether rows exist in `warehouse.*`. It checks `etl_pipeline_runs.status` (`!= 'success'`), marks the orphaned `etl_pipeline_runs` row `'failed'` (`"Worker crashed before commit"`), and re-queues `etl_jobs` if `attempt_count < max_attempts` (`3`).
2. **Crash after TX 2 commits / Uncertain Commit Outcome** (e.g., network drop on `COMMIT` response):
   - Because TX 2 commits `etl_pipeline_runs.status = 'success'` and `etl_jobs.status = 'completed'` atomically with the warehouse writes, a committed run is already marked `completed` and its lease is already released.
   - If the worker receives an `OperationalError` during `COMMIT`, it queries `metadata.etl_pipeline_runs.status` by `run_id` before running TX 3: if `status = 'success'`, it logs completion and exits cleanly without retrying or marking failed.
3. **Duplicate Worker Execution**:
   - Prevented at three layers: `SELECT ... FOR UPDATE SKIP LOCKED` on job claiming, partial unique index `uq_etl_jobs_one_active_per_project`, and the fenced `platform.project_execution_locks` check inside TX 2.

### Retry Eligibility & Idempotency
- **Max Attempts**: `max_attempts = 3`. Eligible only when `etl_pipeline_runs.status != 'success'` and `attempt_count < max_attempts`.
- **Idempotency**: Safe because TX 2 is all-or-nothing and warehouse `ON CONFLICT DO UPDATE` upserts handle boundary-tie reprocessing without duplicates.

---

## 5. Migration Safety & Recovery Procedure

1. **Pre-Migration Backup**:
   ```bash
   pg_dump -Fc -d pipecraft -f backups/pipecraft_pre_v2.dump
   pg_dump -Fc -d pipecraft_test -f backups/pipecraft_test_pre_v2.dump
   ```
2. **Transactional Migration Boundaries**:
   - Wrap `sql/ddl/03_platform_and_workspace_isolation.sql` in `BEGIN; ... COMMIT;`. PostgreSQL 16 executes DDL transactionally, so any error rolls back all schema/constraint changes atomically.
3. **Sequence Synchronization**:
   - After seeding CLI default `(workspace_id=1, project_id=1)`, run `setval(pg_get_serial_sequence(...), MAX(...))` on `platform.workspaces` and `platform.projects` to prevent PK collisions on first web registration.
4. **Forward Verification & CLI Data Preservation Checks**:
   - Verify row counts before and after migration for `warehouse.dim_products`, `warehouse.dim_customers`, `warehouse.fact_sales`, `metadata.etl_pipeline_runs`, and `metadata.etl_watermarks` are identical and all belong to `(workspace_id=1, project_id=1)`.
   - Run `.venv/bin/pytest` (all 23 existing tests) and `python -m src.main run --mode incremental`.
5. **Rollback Conditions & Recovery**:
   - If the migration fails mid-script: PostgreSQL rolls back the `BEGIN ... COMMIT` block automatically; fix the script and re-run.
   - If rollback is required *after* commit before multi-tenant data exists: run `03_rollback_platform_and_workspace_isolation.sql`, which asserts `(SELECT COUNT(*) FROM platform.workspaces) <= 1` before dropping new constraints/columns and restoring original single-tenant constraints.
   - If multi-tenant data already exists: restore from `pg_restore -d pipecraft backups/pipecraft_pre_v2.dump`.
