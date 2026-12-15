# PipeCraft 2.0 — Phase 4G-2: Health Checks & Database Readiness (`OBS-01`)

**Baseline:** `99fedac` (`feat(security): add API rate limiting and trusted proxy handling`)
**Scope:** `OBS-01` only (liveness, persistence-aware readiness, degraded startup; not yet committed).

---

## 1. Liveness vs. Readiness

| Endpoint | Purpose | External Dependencies | Expected Status |
|---|---|---|---|
| `GET /api/v1/health` | Backward-compatible liveness probe | None | `200` `{"status": "ok", "service": "pipecraft-api"}` |
| `GET /api/v1/health/live` | Process liveness probe | None | `200` `{"status": "alive", "service": "pipecraft-api"}` |
| `GET /api/v1/health/ready` | Persistence-aware readiness probe | None in `memory` mode; read-only PostgreSQL check in `postgres` mode | `200` ready / `503` not ready |

- **Rate-Limit & Auth Exemption:** `/api/v1/health`, `/api/v1/health/live`, and `/api/v1/health/ready` require no authentication and are exempt from `RateLimitMiddleware` (`backend/app/middleware/rate_limit.py`).
- **Worker Independence:** Readiness does **not** require a running ETL worker process; worker supervision belongs to `WRK-02` (Phase 4G-4).

---

## 2. Memory vs. PostgreSQL Behavior

- **`PLATFORM_PERSISTENCE=memory`:** `GET /api/v1/health/ready` returns HTTP `200` (`{"status": "ready", "persistence": "memory", "service": "pipecraft-api"}`) without attempting any PostgreSQL connection.
- **`PLATFORM_PERSISTENCE=postgres`:** `GET /api/v1/health/ready` invokes `SqlAlchemyPlatformRepository.verify_schema_ready()`.
  - When DB connectivity and required schema checks succeed: returns HTTP `200` (`{"status": "ready", "persistence": "postgres", "service": "pipecraft-api"}`).
  - On any failure (unreachable DB, query timeout, missing migration `03`/`04`/`05`, or unexpected error): returns HTTP `503` (`{"status": "not_ready", "persistence": "postgres", "service": "pipecraft-api"}`) without leaking SQL, connection strings, credentials, or stack traces.

---

## 3. Exact PostgreSQL Schema & Migration Checks

PipeCraft tracks schema via raw DDL scripts in `sql/ddl/` (no `schema_migrations` / `alembic_version` table). `verify_schema_ready()` performs a single read-only query checking:

- **Connectivity:** `SELECT 1 AS db_ok`
- **Migration 03 (`03_platform_and_workspace_isolation.sql`):** `to_regclass(...) IS NOT NULL` for `platform.users`, `platform.workspaces`, `platform.projects`, `platform.pending_uploads`, `platform.datasets`, `platform.project_execution_locks`, `platform.audit_logs`, and `platform.etl_jobs`.
- **Migration 04 (`04_worker_claim_ownership.sql`):** `information_schema.columns` existence of `claim_token` and `claim_generation` on `platform.etl_jobs`.
- **Migration 05 (`05_data_quality_persistence.sql`):** `to_regclass(...) IS NOT NULL` for `platform.etl_run_source_quality` and `platform.etl_rejected_records`.

> **Read-Only Guarantee:** Health and readiness checks are strictly read-only and never create, alter, or migrate database objects.

---

## 4. Timeout, Failure & Degraded Startup Behavior

- **Bounded Timeouts:** `verify_schema_ready()` executes inside `with self._engine.begin() as conn:` with `SET LOCAL lock_timeout = '1500'` and `SET LOCAL statement_timeout = '2000'` (in addition to engine `connect_timeout`), ensuring pooled connections are returned cleanly and timeouts never leak.
- **Degraded Startup (`backend/app/main.py`):** During FastAPI `lifespan` in `postgres` mode, if `verify_schema_ready()` fails because PostgreSQL is temporarily unavailable or unmigrated, the API logs a warning (exception class name only, no secrets) and continues startup. `/health/live` returns `200`, `/health/ready` returns `503`, and `/health/ready` recovers automatically to `200` once PostgreSQL and migrations `03`–`05` are available.

---

## 5. Local Testing & Verification

```bash
# Run liveness & readiness tests
.venv/bin/pytest tests/test_health_readiness.py -v

# Check endpoints locally
curl -i http://127.0.0.1:8000/api/v1/health/live
curl -i http://127.0.0.1:8000/api/v1/health/ready
```

### Verified Results
- `tests/test_health_readiness.py`: **10 passed, 1 warning in 1.16s**.
- Full Python suite (`.venv/bin/pytest -q`): **103 passed, 1 warning in 8.76s**.
- Production `pipecraft` DB untouched (`8` runs, `platform.etl_run_source_quality` is `NULL`); `.env` untouched (`PLATFORM_PERSISTENCE=memory`).

---

## 6. Operational Limitations

- `/health/ready` executes one lightweight catalog query per call; aggressive external probe intervals (sub-second across many monitors) should be tuned appropriately (e.g. `10s`–`30s` probe intervals).
- Production `pipecraft` currently has migration `03` only; switching `.env` to `PLATFORM_PERSISTENCE=postgres` against `pipecraft` without applying migrations `04` and `05` will cause `/health/ready` to return `503`.
