# PipeCraft 2.0 — Phase 4G-5 Independent Security & Deployment Readiness Audit

**Phase:** 4G-5 — `CFG-02` Deployment Templates, Nginx Edge Protection & Operations Runbook
**Audit Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `6efe72f` (`feat(worker): add database outage resilience and supervision`)
**Audit Type:** Read-Only Independent Security & Deployment Readiness Audit
**Final Decision:** **APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

---

## 1. Executive Summary

Phase 4G-5 delivers illustrative Nginx reverse-proxy and `systemd` API unit templates (`deploy/nginx/pipecraft.conf`, `deploy/systemd/pipecraft-api.service`), a Linux deployment/operations runbook (`docs/PHASE4G5_DEPLOYMENT_AND_OPERATIONS.md`), and the final Phase 4G hardening summary (`docs/PHASE4G_FINAL_OPERATIONAL_HARDENING.md`).

- **Zero application source files, tests, `.env`, or databases were modified.**
- **Zero P0 or P1 defects** were identified.
- **Original audit** identified two P2 (Medium) and two P3 (Low) findings.
- **Post-remediation update:** Both P2 findings (`4G5-01` and `4G5-02`) have been remediated and verified statically, leaving **0 P0, 0 P1, 0 open P2, and 2 open P3** findings.
- `nginx`, `systemd-analyze`, and `mmdc` are not installed on this macOS host, so live syntax validation on a Linux host remains pending.

---

## 2. Baseline and Scope

- **Branch & Ancestor:** `main` with `6efe72f` confirmed as an ancestor of `HEAD`.
- **Phase 4G-5 Created Files:**
  - `deploy/nginx/pipecraft.conf`
  - `deploy/systemd/pipecraft-api.service`
  - `docs/PHASE4G5_DEPLOYMENT_AND_OPERATIONS.md`
  - `docs/PHASE4G_FINAL_OPERATIONAL_HARDENING.md`
- **Preserved Pre-Existing Files:** `frontend/tsconfig.tsbuildinfo` and untracked Phase 2B/4A/4E/4G plan docs remain untouched.

---

## 3. Nginx Syntax and Route Audit

Inspected `deploy/nginx/pipecraft.conf:1-153`:
- **Context Placement:** `upstream`, `map`, `limit_req_zone`, and `limit_conn_zone` (`lines 11-27`) are placed in `http` context; `server` blocks (`lines 32-40`, `45-153`) handle HTTP->HTTPS redirect and HTTPS reverse proxy.
- **Route Precedence & Matching:** Regex locations (`health(/live|/ready)?$`, `auth/(login|register)$`, `projects/[0-9]+/datasets/(upload-url|upload/[^/]+|confirm)$`, `projects/[0-9]+/jobs$`) take precedence over prefix `/api/v1/` (`line 141`) and SPA `/` (`line 77`).
- **`proxy_pass` URI Preservation:** `proxy_pass http://pipecraft_api;` has no trailing URI, preserving original `/api/v1/...` paths intact.

---

## 4. Rate-Limit Audit

- Zones match FastAPI route classifications: `pipecraft_auth` (`10r/m`, `burst=5`), `pipecraft_upload` (`20r/m`, `burst=10`, `limit_conn 4`), `pipecraft_jobs` (`10r/m`, `burst=5`, `POST`-only via `map`), `pipecraft_read` (`120r/m`, `burst=30`).
- Health probes (`location ~ ^/api/v1/health(/live|/ready)?$`) are exempt, and `GET .../jobs` 3-second polling (`20r/m`) is not throttled by `pipecraft_jobs` because `$pipecraft_job_submit_key` evaluates to `""` for `GET`.
- `limit_req_status 429` and `limit_conn_status 429` (`lines 70-71`) are set consistently. Limits are clearly labelled illustrative unvalidated defaults.

---

## 5. Proxy-Trust Audit

Traced `Client -> Nginx -> Uvicorn -> FastAPI (client_ip.py)`:
- Nginx connects to `127.0.0.1:8000` and sets `X-Real-IP $remote_addr`, `X-Forwarded-For $proxy_add_x_forwarded_for`, `X-Forwarded-Proto $scheme`, and `X-Request-ID $http_x_request_id`.
- FastAPI `TRUSTED_PROXIES` defaults to `("127.0.0.1", "::1")`, and `resolve_client_ip()` walks `X-Forwarded-For` right-to-left.
- **Finding `4G5-01`:** `pipecraft-api.service:22` passes `--proxy-headers` without explicit `--forwarded-allow-ips` (which defaults in Uvicorn to `127.0.0.1` only, rewriting `request.client.host` before `client_ip.py` runs). While safe with `server 127.0.0.1:8000`, using `--no-proxy-headers` (letting `client_ip.py` be the single trust boundary) or explicit `--forwarded-allow-ips=127.0.0.1,::1` is cleaner.

---

## 6. Upload Audit

- `client_max_body_size 11m` (`line 67`) aligns with FastAPI `MAX_UPLOAD_SIZE_MB=10` plus multipart overhead.
- `client_body_timeout 30s` (`line 68`), `limit_conn pipecraft_upload_conn 4` (`line 111`), and `proxy_request_buffering off` / `proxy_buffering off` (`lines 112-113`) stream uploads directly to FastAPI's 64 KB bounded reader without Nginx disk buffering.

---

## 7. TLS and CSP Audit

- `TLSv1.2` / `TLSv1.3` (`line 53`), HTTP->HTTPS redirect (`lines 32-40`), HSTS on HTTPS only (`line 60`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`.
- CSP (`line 64`): `script-src 'self'` matches `frontend/index.html` (no external/inline scripts); `style-src 'self' 'unsafe-inline'` supports Recharts/React inline styles; `connect-src 'self'` matches `VITE_API_BASE_URL=/api/v1`; `frame-ancestors 'none'` supplements `X-Frame-Options`. `always` on `server`-level `add_header` ensures headers apply to `429`/`4xx`/`5xx` responses.

---

## 8. API `systemd` Audit

Inspected `deploy/systemd/pipecraft-api.service:1-43`:
- Dedicated `pipecraft` user/group, `/opt/pipecraft`, `EnvironmentFile=/etc/pipecraft/pipecraft.env`, `--host 127.0.0.1 --port 8000 --workers 2 --no-access-log`, `Restart=always`, `RestartSec=5`, `StartLimitIntervalSec=300`, `StartLimitBurst=5`, `TimeoutStopSec=30`, `journald` logging, `NoNewPrivileges=true`, `ProtectSystem=strict`, `ReadWritePaths=/opt/pipecraft/data /opt/pipecraft/logs`.
- Degraded startup (Phase 4G-2) ensures DB unavailability at boot does not crash-loop the API process. `--workers 2` relies on Nginx as primary rate limiter while keeping FastAPI's per-worker limiter as defense-in-depth.

---

## 9. Worker `systemd` Consistency

Matches `deploy/systemd/pipecraft-worker.service` on user/group, `WorkingDirectory`, `EnvironmentFile`, `Restart=always`, `journald`, and hardening directives (`TimeoutStopSec=90` for worker vs `30` for API). Runbook (`docs/PHASE4G5_DEPLOYMENT_AND_OPERATIONS.md:99`) accurately documents `4G4-01` (`JWT_SECRET_KEY` shared requirement) without insecure workarounds.

---

## 10. Secrets Audit

No real credentials, private keys, or `.env` values appear in `deploy/` or `docs/PHASE4G5*`. External `/etc/pipecraft/pipecraft.env` (`0600`, `pipecraft:pipecraft`) and rotation procedures are documented cleanly.

---

## 11. Deployment-Runbook Accuracy

`docs/PHASE4G5_DEPLOYMENT_AND_OPERATIONS.md` matches actual repository paths, Python `3.13`, `requirements.txt`, `VITE_API_BASE_URL=/api/v1 npm run build`, `/api/v1/health/live` & `/ready`, separates safe checks from live service commands, warns against unsafe migration rollbacks, and uses valid Mermaid `flowchart LR` syntax.

---

## 12. Final Phase 4G Summary Verification

`docs/PHASE4G_FINAL_OPERATIONAL_HARDENING.md` accurately cites commits `99fedac`, `d7d2003`, `a4da370`, and `6efe72f`, preserves all open findings (`4G2-01`–`04`, `4G3-01`–`02`, `4G4-01`–`03`), and preserves `DAT-02`, `STR-01`, `STR-02`, and live Linux-host validation as NO-GO blockers.

---

## 13. Static Validation Results

- `git diff --check`: Exited `0`.
- `nginx`, `systemd-analyze`, `mmdc`: **Not installed** on macOS host (`not_installed`). Required on target Linux host:
  - `sudo nginx -t`
  - `sudo systemd-analyze verify /etc/systemd/system/pipecraft-api.service /etc/systemd/system/pipecraft-worker.service`

---

## 14. Findings by Severity

### `4G5-01` — Redundant `--proxy-headers` Without Explicit `--forwarded-allow-ips` **(RESOLVED)**
- **Severity:** **P2 (Medium)** -> **Resolved**
- **Location:** `deploy/systemd/pipecraft-api.service:22-23`
- **Original Evidence:** `ExecStart=... --proxy-headers` relied on Uvicorn's default `--forwarded-allow-ips=127.0.0.1` (omitting `::1`).
- **Remediation Applied & Verified:** Added `--forwarded-allow-ips=127.0.0.1,::1` to `ExecStart` in `deploy/systemd/pipecraft-api.service`, restricting Uvicorn proxy-header trust strictly to loopback Nginx peers and matching `TRUSTED_PROXIES=127.0.0.1,::1`.

### `4G5-02` — Missing `proxy_set_header Connection "";` for Upstream `keepalive` **(RESOLVED)**
- **Severity:** **P2 (Medium)** -> **Resolved**
- **Location:** `deploy/nginx/pipecraft.conf:11-14, 73-81`
- **Original Evidence:** `upstream pipecraft_api` defined `keepalive 16;` and locations set `proxy_http_version 1.1;`, without `proxy_set_header Connection "";`.
- **Remediation Applied & Verified:** Consolidated shared `proxy_http_version 1.1;`, `proxy_set_header Connection "";`, `proxy_set_header` forwarding headers, and `proxy_connect_timeout 5s;` at `server` scope (with no `proxy_set_header` overrides in `location` blocks), ensuring clean Nginx header inheritance and HTTP/1.1 keepalive reuse without duplication.

### `4G5-03` — HSTS `includeSubDomains` Scope Assumption
- **Severity:** **P3 (Low)**
- **Location:** `deploy/nginx/pipecraft.conf:60`
- **Evidence:** `Strict-Transport-Security "max-age=31536000; includeSubDomains" always;` applies to all subdomains of `server_name`.
- **Required Correction:** Non-blocking — document/verify all subdomains support HTTPS before enabling `includeSubDomains`.

### `4G5-04` — Linux Validators Unavailable Locally
- **Severity:** **P3 (Low)**
- **Location:** `deploy/nginx/pipecraft.conf`, `deploy/systemd/pipecraft-api.service`
- **Evidence:** `nginx`, `systemd-analyze`, and `mmdc` are not installed on this macOS host.
- **Required Correction:** Run `nginx -t` and `systemd-analyze verify` on the target Linux host before cutover.

---

## 15. Outstanding Deployment Blockers

Public deployment remains **NO-GO** until `DAT-02` (migrations `04`/`05` on production/RDS), `STR-01` (`S3StorageBackend` + worker decoupling), `STR-02` (orphan cleanup), Linux-host `nginx -t` / `systemd-analyze verify`, TLS cert provisioning, and rate-limit load calibration are completed.

---

## 16. Production Safety Confirmation

No source files, tests, `.env`, SQL migrations, or databases (`pipecraft` remains at `8` runs) were modified, and no commits or pushes were performed.

**Final Recommendation: APPROVED WITH NON-BLOCKING RECOMMENDATIONS**
