# PipeCraft 2.0 — Deployment & Operations Runbook (Phase 4G-5)

**Baseline:** `6efe72f` (`feat(worker): add database outage resilience and supervision`)
**Status:** Illustrative Linux deployment templates & runbook — **not yet executed or validated on a live Linux host**.

---

## A. Architecture

PipeCraft 2.0 separates edge termination, stateless API serving, background ETL execution, and PostgreSQL persistence:

```mermaid
flowchart LR
    Browser["Browser Client"] -->|HTTPS 443| Nginx["Nginx Reverse Proxy\n(TLS + Edge Rate Limit + Static SPA)"]
    Nginx -->|"/api/v1/* -> 127.0.0.1:8000"| API["FastAPI / Uvicorn\n(pipecraft-api.service)"]
    Nginx -->|"Static /opt/pipecraft/frontend/dist"| SPA["React 19 SPA"]
    API -->|"SQLAlchemy + Psycopg 3"| PG["PostgreSQL 16\n(Private 5432 / RDS)"]
    Worker["ETL Background Worker\n(pipecraft-worker.service)"] -->|"SKIP LOCKED + Fenced Leases"| PG
    API -->|"Local / Future S3"| Storage["Dataset & Quarantine Storage"]
    Worker -->|"Read Mapped CSVs & Write Quarantine"| Storage
```

- **Health & Readiness:** `GET /api/v1/health/live` (process liveness, zero DB calls), `GET /api/v1/health/ready` (`SELECT 1` + migrations `03`–`05` check in `postgres` mode), `GET /api/v1/health` (backward-compatible liveness).
- **Rate-Limiting Layers:** Nginx `limit_req_zone` / `limit_conn_zone` is the primary edge control; FastAPI `RateLimitMiddleware` remains enabled as per-process defense-in-depth.

---

## B. Prerequisites

### Required Host Components
- Linux host with `systemd` and `nginx`
- Python `3.13.14` (or `3.13+`) + `venv`
- PostgreSQL `16` (local loopback or private VPC/RDS)
- Node.js + `npm` (for building `frontend/dist/`)

### Optional Future AWS Infrastructure (Not Provisioned in Phase 4G)
- Amazon RDS for PostgreSQL 16 (private subnet, `sslmode=require`)
- Private Amazon S3 bucket + IAM instance role (`STR-01` implementation required first)
- CloudWatch Logs agent shipping `journald` JSON logs

---

## C. Installation Preparation (Instructions Only — Not Executed)

1. **Create dedicated non-root user & directories:**
   ```bash
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin pipecraft
   sudo mkdir -p /opt/pipecraft/data/uploads /opt/pipecraft/data/raw /opt/pipecraft/data/rejected /opt/pipecraft/logs
   sudo install -d -o pipecraft -g pipecraft -m 0750 /etc/pipecraft
   ```
2. **Create Python virtual environment & install dependencies:**
   ```bash
   python3.13 -m venv /opt/pipecraft/.venv
   /opt/pipecraft/.venv/bin/python -m pip install -r /opt/pipecraft/requirements.txt
   ```
3. **Build React frontend with relative API base URL:**
   ```bash
   cd /opt/pipecraft/frontend
   VITE_API_BASE_URL=/api/v1 npm ci
   VITE_API_BASE_URL=/api/v1 npm run build
   ```
4. **Set application ownership:**
   ```bash
   sudo chown -R pipecraft:pipecraft /opt/pipecraft/data /opt/pipecraft/logs
   ```

---

## D. Secrets & Environment Management

Store secrets **only** in `/etc/pipecraft/pipecraft.env` (`chown pipecraft:pipecraft`, `chmod 0600`), never in Git, unit files, or Nginx configs.

Illustrative `/etc/pipecraft/pipecraft.env` (placeholders only):

```dotenv
APP_ENV=production
PLATFORM_PERSISTENCE=postgres
DB_HOST=127.0.0.1
DB_PORT=5432
DB_NAME=pipecraft
DB_USER=pipecraft_app
DB_PASSWORD=<REPLACE_WITH_STRONG_DB_PASSWORD>

# Required >= 32 chars in postgres/production mode.
# Note (4G4-01): Worker currently also reads BackendSettings via build_worker_config().
JWT_SECRET_KEY=<REPLACE_WITH_64_CHAR_RANDOM_SECRET>
JWT_ALGORITHM=HS256
JWT_EXPIRE_MINUTES=60

API_CORS_ORIGINS=https://pipecraft.example.com
TRUSTED_PROXIES=127.0.0.1,::1
STORAGE_BACKEND=local
LOCAL_STORAGE_DIR=data/uploads
MAX_UPLOAD_SIZE_MB=10

LOG_FORMAT=json
LOG_LEVEL=INFO
REQUEST_LOGGING_ENABLED=true
HEALTH_PROBE_LOG_ENABLED=false
RATE_LIMIT_ENABLED=true
```

- **Rotation:** Update `JWT_SECRET_KEY` or `DB_PASSWORD` in `/etc/pipecraft/pipecraft.env` and restart `pipecraft-api` and `pipecraft-worker`. Note that rotating `JWT_SECRET_KEY` invalidates active user sessions immediately.

---

## E. Ordered Deployment Sequence

**Safe preparation checks (read-only / syntax only):**
1. Verify host user, `/opt/pipecraft`, and `/etc/pipecraft/pipecraft.env` (`0600`).
2. Verify PostgreSQL migrations `01`–`05` are applied (after a verified `pg_dump` backup).
3. Place `deploy/nginx/pipecraft.conf` in `/etc/nginx/conf.d/pipecraft.conf` and run `sudo nginx -t`.
4. Place `deploy/systemd/pipecraft-api.service` and `deploy/systemd/pipecraft-worker.service` in `/etc/systemd/system/` and run `sudo systemd-analyze verify /etc/systemd/system/pipecraft-*.service`.

**Live deployment / service-start commands (execute only during authorized cutover):**
5. `sudo systemctl daemon-reload`
6. `sudo systemctl enable --now pipecraft-api pipecraft-worker`
7. `sudo systemctl reload nginx`
8. Verify `curl -fsS https://pipecraft.example.com/api/v1/health/live` -> `200` (`"alive"`).
9. Verify `curl -fsS https://pipecraft.example.com/api/v1/health/ready` -> `200` (`"ready"`).
10. Verify React SPA loads at `https://pipecraft.example.com/` and test login + dataset preview smoke flow.

---

## F. Rollback Procedures

- **Application Rollback:** Checkout previous Git tag/commit in `/opt/pipecraft`, rebuild frontend (`VITE_API_BASE_URL=/api/v1 npm run build`), and run `sudo systemctl restart pipecraft-api pipecraft-worker`.
- **Nginx Rollback:** Restore previous `/etc/nginx/conf.d/pipecraft.conf`, validate with `sudo nginx -t`, and `sudo systemctl reload nginx`.
- **Database Migration Warning:** Never run `03_rollback_*.sql`, `04_rollback_*.sql`, or `05_rollback_*.sql` against a populated production database without verifying data compatibility; prefer restoring the pre-migration `pg_dump -Fc` backup (`pg_restore`).

---

## G. Monitoring, Troubleshooting & Security Checklist

- **API Liveness / Readiness:** `GET /api/v1/health/live` (`200`) and `GET /api/v1/health/ready` (`200` ready / `503` DB or migration issue).
- **Logs & Request Tracing:**
  - API JSON logs: `journalctl -u pipecraft-api -f` (correlate by `request_id` / `X-Request-ID`).
  - Worker logs: `journalctl -u pipecraft-worker -f` (watch for `"Transient PostgreSQL outage"` / `"Permanent worker error"`).
- **Rate-Limit Calibration:** Initial Nginx zones (`10r/m` auth, `20r/m` upload, `10r/m` `POST` jobs, `120r/m` reads) are unvalidated defaults; calibrate from Nginx `429` logs under real traffic.
- **Security Checklist:**
  - TLS 1.2/1.3 active; HTTP `80` redirects to `443`; HSTS enabled only on HTTPS.
  - PostgreSQL (`5432`) and Uvicorn (`8000`) bound privately/loopback only.
  - `TRUSTED_PROXIES=127.0.0.1,::1` matches Nginx loopback proxy.
  - `client_max_body_size 11m` bounds uploads at the edge.
  - `/etc/pipecraft/pipecraft.env` is `0600` owned by `pipecraft`.
