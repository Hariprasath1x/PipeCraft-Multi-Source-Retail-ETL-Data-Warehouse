# PipeCraft 2.0 — Phase 4G Final Operational Hardening Summary

**Date:** 2026-12-10
**Branch:** `main`
**Baseline Commits:**
- `99fedac` — **4G-1 (`SEC-04`):** `feat(security): add API rate limiting and trusted proxy handling`
- `d7d2003` — **4G-2 (`OBS-01`):** `feat(observability): add database readiness health checks`
- `a4da370` — **4G-3 (`OBS-02`):** `feat(observability): add structured logging and request correlation`
- `6efe72f` — **4G-4 (`WRK-02`):** `feat(worker): add database outage resilience and supervision`
- *(Uncommitted — awaiting audit)* **4G-5 (`CFG-02`):** Illustrative Nginx + `systemd` templates and operations runbook

---

## 1. What Phase 4G Completes

1. **4G-1 (`SEC-04`):** Trusted proxy client-IP resolution (`backend/app/middleware/client_ip.py`), bounded in-process sliding-window rate limiter without active-bucket eviction (`backend/app/middleware/rate_limit.py`), and `429` + `Retry-After` responses.
2. **4G-2 (`OBS-01`):** Zero-DB liveness (`/api/v1/health/live`, `/api/v1/health`), persistence-aware read-only readiness (`/api/v1/health/ready` verifying connectivity + migrations `03`–`05`), and degraded startup recovery.
3. **4G-3 (`OBS-02`):** Validated `X-Request-ID` correlation (`ContextVar`-backed), single-line UTC JSON API logging (`backend/app/logging_config.py`), non-destructive nested redaction, low-noise health-probe logging, and preserved CLI plain-text logging.
4. **4G-4 (`WRK-02`):** Transient PostgreSQL outage classification (`is_transient_db_error`), bounded exponential backoff + jitter with interruptible shutdown, intact `(claim_token, claim_generation)` fencing + `UncertainCommitError` reconciliation, and illustrative `deploy/systemd/pipecraft-worker.service`.
5. **4G-5 (`CFG-02`):** Illustrative `deploy/nginx/pipecraft.conf` (TLS, security headers, CSP, edge `limit_req_zone`, `client_max_body_size 11m`), `deploy/systemd/pipecraft-api.service`, and `docs/PHASE4G5_DEPLOYMENT_AND_OPERATIONS.md`.

---

## 2. Preserved Open Audit Findings (Follow-Up Required)

These non-blocking findings from Phase 4G-2, 4G-3, and 4G-4 remain **open** and are **not** resolved by Phase 4G-5:

- **Phase 4G-2:** `4G2-01` (uncached `/health/ready` DB query under probe bursts), `4G2-02` (missing concurrent readiness & pool-cleanup tests), `4G2-03` (Migration 03 check covers `platform.*` tables only), `4G2-04` (broad `except Exception` in startup `lifespan()`).
- **Phase 4G-3:**
  - `4G3-01`: `JsonLogFormatter` reads `record.extra` instead of standard `LogRecord` top-level `extra={...}` attributes.
  - `4G3-02`: `_KV_SECRET_RE` does not redact quoted or JSON-stringified secrets containing spaces in free-form strings.
- **Phase 4G-4:**
  - `4G4-01`: Worker startup (`build_worker_config()`) depends on `JWT_SECRET_KEY` through `get_backend_settings()`.
  - `4G4-02`: Missing positive-jitter and `runner.main()` exit-code tests.
  - `4G4-03`: `db_retry_max_attempts` not exposed via env/CLI & counts initial attempt.

---

## 3. Production-Readiness Status: Still NO-GO for Public Deployment

**PipeCraft 2.0 is NOT automatically production-ready after Phase 4G-5.** The following deployment blockers remain unresolved:

1. **`DAT-02` (High):** Production `pipecraft` currently has migration `03` only; migrations `04` and `05` have not been applied to production/RDS.
2. **`STR-01` (Critical for AWS/Multi-Host):** `S3StorageBackend` (`backend/app/storage/base.py`) is an unimplemented stub, and `backend/worker/runner.py` uses `LocalStorageBackend._safe_path()`.
3. **`STR-02` (Medium):** No automated orphan cleanup exists for expired `pending_uploads` or interrupted quarantine uploads.
4. **Live Host & Load Validation:** `deploy/nginx/pipecraft.conf` and `deploy/systemd/*.service` are **illustrative and deployment-unvalidated** (not yet tested with `nginx -t`, `systemd-analyze verify`, real TLS certs, or production load testing on a Linux host).
