# PipeCraft Phase 3A — PostgreSQL Platform Persistence

**Status**: Implemented and verified against `pipecraft_test`.  
**Important**: Production `PLATFORM_PERSISTENCE` in `.env` remains `memory`; PostgreSQL application mode has **not** been activated in production.

---

## 1. Repository Architecture

- **`PlatformRepository` Protocol** (`backend/app/repositories/platform_repo.py`): Defines the persistence contract for users, workspaces, projects, pending uploads, datasets, column mappings, and audit logs.
- **`InMemoryPlatformRepository`**: Retained for isolated unit tests and zero-DB local development (`PLATFORM_PERSISTENCE=memory`).
- **`SqlAlchemyPlatformRepository`** (`backend/app/repositories/sqlalchemy_platform_repo.py`): Implements every `PlatformRepository` method using SQLAlchemy 2.x Core (`Table` definitions aligned with `sql/ddl/03_platform_and_workspace_isolation.sql`) and `psycopg` v3 (`postgresql+psycopg://`).

---

## 2. Method Implementations & Session Lifecycle

- **Short-Lived Transactions**: Each repository method opens and closes its own `with self._engine.begin() as conn:` (for writes) or `with self._engine.connect() as conn:` (for reads). No global mutable sessions are shared across requests or threads.
- **Users & Workspaces**: `create_user_and_workspace()` atomically inserts into `platform.users` (salted `scrypt` password hash only) and `platform.workspaces` (`is_cli_default=FALSE`) in one transaction, catching `IntegrityError` on duplicate emails to raise `ValueError`.
- **Projects & Datasets**: `create_project`, `list_projects`, `get_project`, `soft_delete_project`, `create_pending_upload`, `get_pending_upload`, `mark_upload_received`, `create_dataset`, `list_datasets`, `get_dataset`, `update_dataset_mapping`, and `count_datasets` persist JSONB column profiles, sample records, and mappings.
- **Audit Logging**: `record_audit_log()` persists `user.registered`, `user.logged_in`, `project.created`, `project.deleted`, `dataset.confirmed`, and `dataset.mapped` to `platform.audit_logs`.

---

## 3. Configuration, Startup Verification & Isolation

- `BackendSettings.from_env()` (`backend/app/config.py`) validates `PLATFORM_PERSISTENCE` is `"memory"` or `"postgres"`.
- `get_platform_repo()` (`backend/app/dependencies.py`) instantiates `SqlAlchemyPlatformRepository` in `"postgres"` mode and **never** falls back silently to `"memory"`.
- FastAPI `lifespan` (`backend/app/main.py`) runs `verify_schema_ready()` (read-only `SELECT to_regclass(...)`) when `PLATFORM_PERSISTENCE=postgres`, failing clearly if PostgreSQL is unreachable or unmigrated without ever creating or altering tables at startup.
- **Workspace/Project Isolation**: Every project, pending-upload, and dataset read/update/delete filters explicitly by `(workspace_id, project_id)` (never by `dataset_id`, `upload_token`, or `project_id` alone):
  - `get_pending_upload(workspace_id, project_id, upload_token)` and `mark_upload_received(workspace_id, project_id, upload_token, size_bytes) -> bool` enforce `(workspace_id, project_id)` ownership and verify `rowcount > 0` on updates.
  - `get_dataset(workspace_id, project_id, dataset_id)` and `update_dataset_mapping(workspace_id, project_id, dataset_id, mapping, status)` enforce `(workspace_id, project_id)` ownership.
  - Dataset preview and column-mapping routes (`GET /api/v1/projects/{project_id}/datasets/{dataset_id}/preview` and `POST /api/v1/projects/{project_id}/datasets/{dataset_id}/mapping`) enforce project ownership via `Depends(require_project_access)` before accessing or mutating datasets.

---

## 4. Verification Results

- **Python Pytest Suite (`.venv/bin/pytest`)**: **52 passed, 1 warning in 2.85s** (including 5 PostgreSQL integration tests in `tests/test_postgres_platform_repo.py` covering CRUD persistence across separate repo instances, cross-workspace isolation, same-workspace cross-project dataset/pending-upload isolation, FastAPI `TestClient` E2E with `SqlAlchemyPlatformRepository`, and unreachable-DB startup failure, plus in-memory cross-project tests in `tests/test_backend_api.py`).
- **CLI Incremental Check (`pipecraft_test`)**: `DB_NAME=pipecraft_test .venv/bin/python -m src.main run --mode incremental` completed `run_id=1` (`status=success`).
- **Frontend (`frontend/`)**: `npm run build` (`1.92s`), `npm run lint` (`0` errors), `npm test` (**4 passed in 1.56s**).
- **Production `pipecraft` DB**: Untouched (`prod_max_run=8`, `prod_runs=8`).

---

## 5. Known Limitations

- `dashboard/summary` and project `last_run_status` still report `0` / `None` until Phase 3B connects `platform.etl_jobs` and the asynchronous worker (`backend/worker/runner.py`).
- Production `.env` still uses `PLATFORM_PERSISTENCE=memory` pending Phase 3B worker integration.
