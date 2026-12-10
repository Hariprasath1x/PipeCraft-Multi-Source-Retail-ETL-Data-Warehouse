# PipeCraft 2.0 — Phase 4G-1: API Rate Limiting & Trusted Proxy Security (`SEC-04`)

**Baseline:** `915c40b` (`fix(security): harden uploads and database configuration`)
**Scope:** `SEC-04` only (in-process rate limiting & trusted client-IP resolution; not yet committed).

---

## 1. Route Groups and Initial Limits

| Route Group | Matched Endpoints | Key Strategy | Default Limit |
|---|---|---|---|
| `auth` | `POST /api/v1/auth/login`, `POST /api/v1/auth/register` | `ip:<client_ip>` | `10` req / `60s` |
| `upload` | `POST /api/v1/projects/{id}/datasets/upload-url`, `PUT .../upload/{token}`, `POST .../datasets/confirm` | `user:<user_id>` (fallback `ip:<client_ip>`) | `20` req / `60s` |
| `jobs` | `POST /api/v1/projects/{id}/jobs` | `user:<user_id>` (fallback `ip:<client_ip>`) | `10` req / `60s` |
| `write` | `POST /api/v1/auth/logout`, `POST /api/v1/projects`, `DELETE /api/v1/projects/{id}`, `POST .../datasets/{id}/mapping` | `user:<user_id>` (fallback `ip:<client_ip>`) | `20` req / `60s` |
| `write_unclassified` | Any other `POST`, `PUT`, `PATCH`, `DELETE` under `/api/v1/*` | `user:<user_id>` (fallback `ip:<client_ip>`) | `10` req / `60s` |
| `read` | `GET` and `HEAD` under `/api/v1/*` (including `GET .../jobs` 3-second polling, warehouse, quality, analytics) | `user:<user_id>` (fallback `ip:<client_ip>`) | `120` req / `60s` |
| *Exempt* | `/api/v1/health`, `/api/v1/health/live`, `/api/v1/health/ready`, `/docs`, `/redoc`, `/openapi.json`, `OPTIONS` | — | Unlimited |

- **Key Safety:** Authenticated routes derive `user:<user_id>` from validated JWT `sub` claims; raw JWT strings are never used as keys or logged.
- **Polling Compatibility:** Active UI job polling (`JobRunsPanel.tsx` every `3s` = `20 req/min`) remains well below the `120 req/min` default `read` threshold.
- **Note on Defaults:** These thresholds are configurable initial defaults (`RATE_LIMIT_*` env vars), not production-validated load guarantees.

---

## 2. Trusted Client-IP Boundary (`backend/app/middleware/client_ip.py`)

- `resolve_client_ip(request, trusted_proxies)` treats `request.client.host` as the authoritative immediate peer.
- `TRUSTED_PROXIES` defaults to loopback only (`("127.0.0.1", "::1")`), validated as IPv4/IPv6 addresses or CIDRs via `ipaddress.ip_network(..., strict=False)`.
- `X-Forwarded-For` (and `X-Real-IP` fallback) are honored **only** when the immediate peer belongs to `TRUSTED_PROXIES`.
- For `X-Forwarded-For`, every hop is validated with `ipaddress.ip_address`; malformed entries cause immediate rejection and fallback to the peer IP. Valid chains are walked **right to left** to return the rightmost untrusted hop, preventing client-side spoofing of leftmost entries.
- Missing `request.client` returns `"unknown"`; non-IP test peers (e.g. `"testclient"`) are returned verbatim without trusting forwarded headers.

---

## 3. HTTP `429` Behavior & Middleware Ordering

- Implemented in `backend/app/middleware/rate_limit.py` (`SlidingWindowRateLimiter` + `RateLimitMiddleware`) using `dict`, `collections.deque`, and `threading.Lock` (no Redis or external dependencies).
- Expired timestamps are evicted per check, expired buckets are pruned periodically, and total retained keys are capped at `RATE_LIMIT_MAX_KEYS` (`10000` default). Active buckets are **never** evicted to admit new keys; when capacity remains full after pruning, new keys receive a capacity-pressure `429` with a conservative `Retry-After` estimate (`window_seconds`).
- Rejected requests receive HTTP `429 Too Many Requests`, a `Retry-After` header (`>= 1` second), and `{"detail": "Rate limit exceeded. Please retry later."}`.
- `RateLimitMiddleware` is registered **before** `CORSMiddleware` in `backend/app/main.py` so `CORSMiddleware` remains outermost and attaches CORS headers to `429` responses.
- Setting `RATE_LIMIT_ENABLED=false` disables throttling without affecting JWT authentication or workspace/project authorization.

---

## 4. Limitations & Remaining Deployment Blockers

- **Single-Process Scope:** The in-memory `SlidingWindowRateLimiter` is defense-in-depth only. It does **not** synchronize counters across multiple Uvicorn worker processes or multiple EC2 instances.
- **Primary Public Control Pending (`CFG-02` / Phase 4G-5):** Nginx `limit_req_zone` edge rate limiting remains required before public deployment.
- **Other Outstanding Blockers:** `OBS-01` (`/health/ready`), `OBS-02` (`X-Request-ID` + structured JSON logs), `WRK-02` (`systemd` supervision + worker DB-outage resilience), `STR-01`/`STR-02` (`S3StorageBackend`), and `DAT-02` (production migrations `04` and `05`).

---

## 5. Verification Results (Executed After Final Edit)

- **Rate Limiting Suite (`tests/test_rate_limiting.py`):** **15 passed, 1 warning in 1.21s**.
- **Full Python Suite (`.venv/bin/pytest -q`):** **91 passed, 1 warning in 11.88s** (includes all 9 `tests/test_p0_security_hardening.py` tests).
- **Frontend (`cd frontend && npm run build && npm run lint && npm test`):** `tsc -b && vite build` (`1.92s`), `eslint .` (`0` errors), Vitest (**16 passed** across 5 test files).
- **CLI Incremental Regression (`pipecraft_test`):** `DB_NAME=pipecraft_test .venv/bin/python -m src.main run --mode incremental` completed `run_id=1` (`status=success`, `Warehouse: {'products': 194, 'customers': 25, 'facts': 50}`).
- **Database & Config Safety:** Production `pipecraft` DB untouched (`8` runs, `platform.etl_run_source_quality` is `NULL`); `.env` untouched (`PLATFORM_PERSISTENCE=memory`).
- **Git Diff Check:** `git diff --check` exited `0`.
