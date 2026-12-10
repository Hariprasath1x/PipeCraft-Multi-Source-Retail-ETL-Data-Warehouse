# PipeCraft 2.0 — Phase 4F: P0 Application Security & Configuration Hardening

**Status:** Implemented and verified against `pipecraft_test` (not yet committed; awaiting review).
**Important:** Production `PLATFORM_PERSISTENCE` in `.env` remains `memory`; production `pipecraft` has **not** been modified.

---

## 1. Implementation Summary

Phase 4F remediates the application-level P0 findings identified in `docs/PHASE4E_PLATFORM_HARDENING_AUDIT.md`:
- **`SEC-01` (Fail-Fast JWT Secret Validation):** Enforces explicit, non-placeholder `JWT_SECRET_KEY` (`>= 32` chars) when `PLATFORM_PERSISTENCE=postgres` or `APP_ENV=production`, while preserving ephemeral per-process secrets for local `memory` + `development` mode.
- **`SEC-02` (Bounded Streaming Upload & Atomic Upload Reservation):** Replaces unbounded `await file.read()` with 64 KB chunked streaming capped at `max_upload_size_bytes + 1`, returning HTTP `413` immediately, rejecting empty uploads (`400`), closing `UploadFile` in `finally`, and cleaning up storage on failure. Uses `reserve_pending_upload()` (`uploaded_size_bytes = -1`) and `release_upload_reservation()` (`-1 -> NULL` on failure) so sequential or concurrent duplicate `PUT`s receive HTTP `409 Conflict` without overwriting an active or completed upload (zero schema changes required).
- **`SEC-03` (Atomic Single-Use Upload Confirmation & Pre-Read Size Check):** Enforces `expires_at` (`410`), `uploaded_size_bytes` presence/match (`400`), `max_upload_size_bytes` (`413`), `StorageBackend.get_size()` metadata check **before** calling `get_bytes()`, invalid CSV cleanup (deleting both storage object and pending token), and atomic single-transaction `consume_pending_upload_and_create_dataset()` (`DELETE ... RETURNING` + `INSERT INTO platform.datasets` + `INSERT INTO platform.audit_logs`), returning `409 Conflict` on duplicate/concurrent confirmation.
- **`CFG-01` (Database Connection Hardening):** Configures `connect_timeout`, `pool_size`, `max_overflow`, `pool_recycle`, `pool_pre_ping=True`, and default `lock_timeout` (`5000ms`) in `get_engine()` without imposing a short global `statement_timeout` on ETL work (`0` by default), plus per-heartbeat `SET LOCAL lock_timeout = '3000'` and `SET LOCAL statement_timeout = '4000'` in `_LeaseHeartbeatThread`.

---

## 2. Files Changed

- `backend/app/config.py`
- `backend/app/repositories/platform_repo.py`
- `backend/app/repositories/sqlalchemy_platform_repo.py`
- `backend/app/routers/datasets.py`
- `backend/app/storage/base.py`
- `backend/app/storage/local.py`
- `config/settings.py`
- `src/db/connection.py`
- `src/services/etl_service.py`
- `tests/test_p0_security_hardening.py` (new)
- `docs/PHASE4F_P0_SECURITY_HARDENING.md` (new)

---

## 3. Security Decisions & Configuration Behavior

- `BackendSettings.from_env()` checks `APP_ENV` (`development` default) and `PLATFORM_PERSISTENCE` (`memory` default).
- Known placeholders (`change-me-to-a-long-random-secret-in-production`, `changeme`, `secret`, `dev-secret`), empty values, and secrets `< 32` characters raise `ValueError` at startup in `postgres` or `production` modes without logging secret values.

---

## 4. Upload Lifecycle & Transaction Guarantees

1. `PUT /api/v1/projects/{project_id}/datasets/upload/{upload_token}` streams at most `max_upload_size_bytes + 1` bytes in 64 KB chunks; oversized or empty payloads never mark `pending_uploads.uploaded_size_bytes` and delete any storage object.
2. `POST /api/v1/projects/{project_id}/datasets/confirm` validates expiry (`410`), `uploaded_size_bytes` presence/declared-size match (`400`), `max_upload_size_bytes` (`413`), stored object existence/size (`400`), and CSV structure (`422`, deleting both object and pending token on failure).
3. `consume_pending_upload_and_create_dataset()` atomically deletes the `pending_uploads` row (`DELETE ... RETURNING`), inserts `platform.datasets`, and inserts `platform.audit_logs` in a single transaction—preventing concurrent double-confirmation (`UploadTokenConsumedError` -> `409`) and rolling back token deletion if dataset insertion fails.

---

## 5. Database Timeout & Connection-Pool Decisions

- `Settings` exposes `DB_CONNECT_TIMEOUT_SECONDS` (`5`), `DB_POOL_SIZE` (`5`), `DB_MAX_OVERFLOW` (`10`), `DB_POOL_RECYCLE_SECONDS` (`1800`), `DB_LOCK_TIMEOUT_MS` (`5000`), and `DB_STATEMENT_TIMEOUT_MS` (`0`, disabled globally).
- `get_engine()` passes `connect_timeout` and `-c lock_timeout=...` (plus `-c statement_timeout=...` only when `> 0`) via Psycopg `connect_args`.
- `_LeaseHeartbeatThread` sets `SET LOCAL lock_timeout = '3000'` and `SET LOCAL statement_timeout = '4000'` on real SQLAlchemy connections so lease heartbeats cannot hang beyond the 5s shutdown join timeout.

---

## 6. Verification Results

- **Phase 4F P0 Tests (`tests/test_p0_security_hardening.py`):** **9 passed, 1 warning in 1.59s** (`SEC-01`, `SEC-02` bounded read spy + exact/over/empty + `mark_upload_received` failure/exception cleanup + sequential/concurrent `PUT` prevention, `SEC-03` expiry/mismatch/oversized `get_size`/cleanup/single-use/concurrent HTTP & repo confirm & rollback, `CFG-01` engine pooling/timeouts + real `pipecraft_test` `SHOW lock_timeout` / `SHOW statement_timeout` & `SET LOCAL` non-leakage on same pooled `pg_backend_pid()`).
- **Full Python Suite (`.venv/bin/pytest`):** **76 passed, 1 warning in 7.76s** (0 failed, 0 skipped).
- **Frontend (`cd frontend && npm run build && npm run lint && npm test`):** `tsc -b && vite build` (`1.96s`), `eslint .` (`0` errors), Vitest (**16 passed** across 5 test files).
- **CLI Incremental Regression (`pipecraft_test`):** `DB_NAME=pipecraft_test .venv/bin/python -m src.main run --mode incremental` completed `run_id=1` (`status=success`, `Warehouse: {'products': 194, 'customers': 25, 'facts': 50}`).
- **Production `pipecraft` DB:** Untouched (`prod_runs=8`, `prod_max_run=8`, `prod_m05=NULL`); `.env` remains in `memory` mode.

---

## 7. Remaining Limitations & Deployment Readiness

- **Remaining P0/P1 Blockers before public AWS deployment:**
  - `SEC-04`: Reverse-proxy (Nginx) / API rate limiting on auth & upload endpoints.
  - `STR-01` / `STR-02`: `S3StorageBackend` implementation (`boto3` + IAM role), worker decoupling from `LocalStorageBackend._safe_path()`, and orphan object cleanup.
  - `DAT-02`: Applying migrations `04` and `05` to target production/RDS PostgreSQL after verified `pg_dump`.
  - `OBS-01` / `OBS-02` / `WRK-02`: `/health/ready`, `X-Request-ID` + structured JSON logs, and `systemd` supervision.
