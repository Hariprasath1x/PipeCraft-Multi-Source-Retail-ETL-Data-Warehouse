# PipeCraft 2.0 — Phase 4G-2 Independent Technical Audit Report

**Phase:** 4G-2 — `OBS-01` Health Checks & Database Readiness
**Audit Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `99fedac` (`feat(security): add API rate limiting and trusted proxy handling`)
**Audit Type:** Read-Only Independent Technical Audit
**Final Decision:** **APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

---

## 1. Executive Summary

Phase 4G-2 implements process liveness (`GET /api/v1/health/live`), backward-compatible liveness (`GET /api/v1/health`), persistence-aware readiness (`GET /api/v1/health/ready`), read-only PostgreSQL schema/migration verification for migrations `03`, `04`, and `05`, and degraded startup with automatic readiness recovery.

All P0/P1 operational, security, and database-safety requirements are satisfied:
- Zero P0 or P1 defects were found.
- Two **P2** (non-blocking) and two **P3** (low-severity) findings were identified, primarily around readiness probe caching under burst polling and test coverage of concurrent/pool-cleanup behavior.
- All `10` focused tests in `tests/test_health_readiness.py` and all `103` tests in the full Python suite pass against isolated test infrastructure (`pipecraft_test` and in-memory mocks).

---

## 2. Audit Scope and Methodology

Inspected files:
- **Implementation:** `backend/app/routers/health.py`, `backend/app/main.py`, `backend/app/repositories/platform_repo.py`, `backend/app/repositories/sqlalchemy_platform_repo.py`, `backend/app/middleware/rate_limit.py`, `backend/app/config.py`, `backend/app/dependencies.py`
- **Tests:** `tests/test_health_readiness.py`, `tests/test_backend_api.py`, `tests/test_postgres_platform_repo.py`, `tests/test_rate_limiting.py`
- **Migrations:** `sql/ddl/03_platform_and_workspace_isolation.sql`, `sql/ddl/04_worker_claim_ownership.sql`, `sql/ddl/05_data_quality_persistence.sql`
- **Documentation:** `docs/PHASE4G_OPERATIONAL_HARDENING_PLAN.md`, `docs/PHASE4G2_HEALTH_READINESS.md`

Executed read-only verification commands:
- `.venv/bin/pytest tests/test_health_readiness.py -v`
- `.venv/bin/pytest -q`
- `git diff --check`
- `git status --short`

---

## 3. Implementation Architecture

- `backend/app/routers/health.py:15-62` registers three unauthenticated endpoints under `/api/v1`: `/health`, `/health/live`, and `/health/ready`.
- `backend/app/repositories/platform_repo.py:178,370` adds `verify_schema_ready() -> None` to `PlatformRepository` and a no-op implementation on `InMemoryPlatformRepository`.
- `backend/app/repositories/sqlalchemy_platform_repo.py:251-309` implements `SqlAlchemyPlatformRepository.verify_schema_ready()` using a single read-only SQLAlchemy `begin()` block with local lock/statement timeouts.
- `backend/app/main.py:28-42` updates FastAPI `lifespan()` to log a sanitized warning and continue startup in degraded mode if PostgreSQL is unreachable or unmigrated at boot.

---

## 4. Health Endpoint Review

| Check | Status | Evidence |
|---|---|---|
| Existing `/api/v1/health` compatibility | Pass | `backend/app/routers/health.py:15-18` returns `200 {"status": "ok", "service": "pipecraft-api"}`; verified by `tests/test_backend_api.py:42-45`. |
| `/api/v1/health/live` independent of PostgreSQL | Pass | `backend/app/routers/health.py:21-24` performs zero DB or repo calls. |
| Memory readiness does not touch PostgreSQL | Pass | `backend/app/routers/health.py:33-41` returns `200` immediately when `settings.platform_persistence == "memory"`. |
| PostgreSQL readiness verifies DB + schema | Pass | `backend/app/routers/health.py:43-62` delegates to `repo.verify_schema_ready()` and returns `200` / `503`. |
| Unexpected failures redacted | Pass | `backend/app/routers/health.py:45-53` catches `Exception` and returns fixed JSON without exception text, SQL, or credentials. |
| Worker independence | Pass | Neither `health.py` nor `verify_schema_ready()` checks worker process liveness. |
| Unauthenticated & rate-limit exempt | Pass | No auth dependency on `health.py`; `backend/app/middleware/rate_limit.py:42-44` exempts `/api/v1/health`, `/api/v1/health/live`, and `/api/v1/health/ready`. |

---

## 5. Migration History and Schema Verification

PipeCraft does **not** maintain a `schema_migrations` or `alembic_version` table; migrations `01`–`05` are raw transactional SQL scripts in `sql/ddl/`. Therefore, readiness verifies the resulting catalog objects directly (`backend/app/repositories/sqlalchemy_platform_repo.py:256-309`):

- **Connectivity:** `SELECT 1 AS db_ok`.
- **Migration 03 (`03_platform_and_workspace_isolation.sql`):** Verifies `to_regclass(...) IS NOT NULL` for all 8 new `platform.*` tables (`users`, `workspaces`, `projects`, `pending_uploads`, `datasets`, `project_execution_locks`, `audit_logs`, `etl_jobs`). *(Note: `03` also alters `staging.*`, `warehouse.*`, and `metadata.*` to add `workspace_id`/`project_id`; see Finding `4G2-03`.)*
- **Migration 04 (`04_worker_claim_ownership.sql`):** Verifies `information_schema.columns` existence of `claim_token` and `claim_generation` on `platform.etl_jobs`.
- **Migration 05 (`05_data_quality_persistence.sql`):** Verifies `to_regclass(...) IS NOT NULL` for `platform.etl_run_source_quality` and `platform.etl_rejected_records`.

Missing any of `has_m03`, `has_m04`, or `has_m05` raises `RuntimeError`, causing `/api/v1/health/ready` to return HTTP `503`.

---

## 6. Database Read-Only and Connection Safety

- **Read-Only:** `verify_schema_ready()` executes only `SET LOCAL lock_timeout = '1500'`, `SET LOCAL statement_timeout = '2000'`, and a single `SELECT` query (`sqlalchemy_platform_repo.py:253-293`). No DML or DDL is executed.
- **Timeouts:** `SET LOCAL` applies only to the current transaction and cannot leak onto pooled connections.
- **Connection Cleanup:** `with self._engine.begin() as conn:` guarantees connection return/rollback on both normal exit and exceptions.
- **Pool Saturation Risk:** No short-TTL readiness cache exists (see Finding `4G2-01`).

---

## 7. Startup, Degraded Operation and Recovery

- `backend/app/main.py:33-41` catches `Exception` from `_singleton_postgres_repo().verify_schema_ready()` during `lifespan()`, logs a warning with `type(exc).__name__` only, and yields.
- Configuration errors (`BackendSettings.from_env()` in `create_app()`) still fail fast before `lifespan()` runs.
- Because `_singleton_postgres_repo()` creates the SQLAlchemy `Engine` lazily, temporary PostgreSQL unavailability at boot does not crash the API; `/health/live` serves `200`, `/health/ready` serves `503`, and `/health/ready` automatically recovers to `200` when PostgreSQL and migrations `03`–`05` become available.

---

## 8. Persistence Configuration Review

- `BackendSettings.from_env()` (`backend/app/config.py`) restricts `PLATFORM_PERSISTENCE` to `{"memory", "postgres"}` and enforces strict `JWT_SECRET_KEY` validation (`>= 32` chars, non-placeholder) in `postgres` and `production` modes.
- `get_platform_repo()` (`backend/app/dependencies.py:41-51`) selects `InMemoryPlatformRepository` or `SqlAlchemyPlatformRepository` with no silent fallback.
- `memory` mode never touches PostgreSQL during startup or `/health/ready`.

---

## 9. API Compatibility and Security

- Routes are registered under `/api/v1` (`backend/app/main.py:76-77`).
- `CORSMiddleware` wraps `RateLimitMiddleware` (`backend/app/main.py:53-66`).
- Error responses from `/health/ready` return only `{"status": "not_ready", "persistence": "postgres", "service": "pipecraft-api"}` (`backend/app/routers/health.py:48-52`), preventing secret/DSN/SQL leakage.

---

## 10. Test Coverage and Execution Results

### Executed Commands & Results
1. `.venv/bin/pytest tests/test_health_readiness.py -v`: **10 passed, 1 warning in 1.10s** (`StarletteDeprecationWarning` on `httpx` in `fastapi/testclient.py`).
2. `.venv/bin/pytest -q`: **103 passed, 1 warning in 8.83s**.
3. `git diff --check`: Exited `0`.

*(Frontend build/lint/Vitest were not executed in this audit because no frontend files or frontend-consumed contracts changed in Phase 4G-2.)*

### Test Quality & Limitations
- Real `pipecraft_test` connectivity, unreachable TCP port `503`, and degraded startup + recovery against real `test_db_engine` are genuinely exercised.
- Missing-migration tests (`has_m03`, `has_m04`, `has_m05`) use `_mock_schema_engine` (appropriate because tests must not mutate `pipecraft_test` schema), and no test exercises concurrent `/health/ready` requests or asserts pool checkout counts after repeated calls (see Finding `4G2-02`).

---

## 11. Findings Register (P0–P3)

### `4G2-01` — Uncached `/health/ready` Database Query Under Probe Bursts
- **Severity:** **P2 (Medium)**
- **Location:** `backend/app/routers/health.py:27-62`, `backend/app/repositories/sqlalchemy_platform_repo.py:251-293`
- **Actual Behavior:** Every `GET /api/v1/health/ready` request in `postgres` mode opens a pooled connection and executes `SET LOCAL` + catalog query.
- **Why It Matters:** `DB_POOL_SIZE=5` (`max_overflow=10`). Frequent probes from multiple load balancers or aggressive monitoring intervals could compete with API/worker DB connections.
- **Realistic Failure Scenario:** Multiple external health checkers polling `/health/ready` every second during a slow RDS failover queue behind `connect_timeout` / `statement_timeout`, consuming pool slots.
- **Recommended Correction:** Add a lightweight `2s`–`5s` thread-safe TTL cache for readiness results (or document mandatory `>= 10s` probe intervals in Nginx/ALB templates).
- **Blocks Approval?** **No** (single-EC2 deployment with standard `10s`–`30s` health intervals is safe).

### `4G2-02` — Missing Concurrent Readiness & Pool-Cleanup Tests
- **Severity:** **P2 (Medium)**
- **Location:** `tests/test_health_readiness.py:113-264`
- **Actual Behavior:** Tests verify sequential single-call readiness and mock missing migrations, without testing concurrent `/health/ready` calls or asserting `pool.checkedout() == 0` / `SET LOCAL` timeout behavior on `pipecraft_test`.
- **Why It Matters:** Pool leaks or concurrency bugs under simultaneous readiness probes would not be caught by the test suite.
- **Recommended Correction:** Add a test running repeated/concurrent `GET /api/v1/health/ready` requests against `test_db_engine` and asserting `test_db_engine.pool.checkedout() == 0` (or equivalent pool check).
- **Blocks Approval?** **No**.

### `4G2-03` — Migration 03 Check Verifies `platform.*` Tables Only
- **Severity:** **P3 (Low)**
- **Location:** `backend/app/repositories/sqlalchemy_platform_repo.py:261-270` vs `sql/ddl/03_platform_and_workspace_isolation.sql:158-285`
- **Actual Behavior:** `has_m03` checks all 8 new `platform.*` tables, not the `workspace_id`/`project_id` columns added to `staging.*`, `warehouse.*`, and `metadata.*`.
- **Why It Matters:** While `03_platform_and_workspace_isolation.sql` runs in a single `BEGIN...COMMIT` transaction, checking only `platform.*` would miss partial manual edits to `warehouse.fact_sales`.
- **Recommended Correction:** Optionally include `warehouse.fact_sales.workspace_id` / `project_id` in the `has_m03` check.
- **Blocks Approval?** **No**.

### `4G2-04` — Broad `except Exception` in Startup `lifespan()`
- **Severity:** **P3 (Low)**
- **Location:** `backend/app/main.py:34-41`
- **Actual Behavior:** Catches all `Exception` subclasses from `_singleton_postgres_repo().verify_schema_ready()`, logs `type(exc).__name__`, and continues startup.
- **Why It Matters:** Intentional for degraded startup without leaking DSNs/passwords, though catching `(SQLAlchemyError, RuntimeError, OSError)` would be slightly narrower.
- **Recommended Correction:** Narrow to `(SQLAlchemyError, RuntimeError, OSError)` when convenient.
- **Blocks Approval?** **No**.

---

## 12. Required Corrections

None required prior to Phase 4G-2 commit. All P0/P1 requirements are met.

---

## 13. Non-Blocking Recommendations

1. Add a brief (`2s`–`5s`) thread-safe TTL cache or document `>= 10s` probe intervals for `/api/v1/health/ready` (`4G2-01`).
2. Add a concurrent readiness + connection-pool checkout test in `tests/test_health_readiness.py` (`4G2-02`).
3. Consider checking `warehouse.fact_sales.project_id` in `has_m03` (`4G2-03`) and narrowing `lifespan()` exception handling (`4G2-04`).

---

## 14. Final Approval Decision

**Decision: APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

Phase 4G-2 cleanly separates liveness (`/health/live`, `/health`) from persistence-aware readiness (`/health/ready`), verifies migrations `03`, `04`, and `05` in a bounded read-only query, redacts all internal errors, supports safe degraded startup and automatic recovery, preserves rate-limit exemptions, and passes all `103` Python tests with zero database/environment side effects.
