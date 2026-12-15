# PipeCraft — `PRA-01`: Post-`PG-01` Platform Architecture & Deployment Readiness Assessment

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch:** `main`
**HEAD / `origin/main`:** `d7a6f1becd2bde7546080cb6161499d9da929145` (synchronized)
**Mode:** **STRICTLY READ-ONLY ASSESSMENT — NO CODE, CONFIG, DB, OR CLOUD CHANGES**

---

## 1. Executive Summary

Following completion of `DAT-02` (PostgreSQL migrations 04 and 05 applied to `pipecraft`) and `PG-01` (PostgreSQL persistence activated and verified end-to-end with a controlled single-job ETL run), PipeCraft is **fully functional for local PostgreSQL-backed development and demonstration**.

- **Local Development:** `IMPLEMENTED AND VERIFIED`
- **Portfolio-Grade Hosted Deployment:** `PARTIALLY IMPLEMENTED` (ready in application code/templates; requires containerization/orchestration, managed Postgres/object storage, and live deployment verification)
- **AWS Deployment:** `PARTIALLY IMPLEMENTED` (`S3StorageBackend` implemented and unit-tested, but live AWS S3/IAM/RDS/ECS/EC2 validation is pending)

---

## 2. Architecture Assessment (Current Codebase)

### A. Backend & API (`backend/app/`)
- **Status:** `IMPLEMENTED AND VERIFIED`
- **Evidence:** FastAPI app (`backend/app/main.py`) with `/api/v1` routers (`auth.py`, `projects.py`, `datasets.py`, `jobs.py`, `warehouse.py`, `quality.py`, `analytics.py`, `health.py`), JWT auth (`create_access_token()`, `get_current_user()`), workspace/project isolation (`require_project_access()`), rate-limiting middleware (`backend/app/middleware/rate_limit.py`), request ID correlation & structured JSON logging (`logging_config.py`), and liveness/readiness endpoints (`/api/v1/health/live`, `/api/v1/health/ready`).
- **Limitation:** Single-process in-memory sliding-window rate limiter; sufficient for single-instance portfolio hosting.

### B. Persistence & Data Model (`backend/app/repositories/`, `sql/ddl/`)
- **Status:** `IMPLEMENTED AND VERIFIED`
- **Evidence:** `SqlAlchemyPlatformRepository` (`sqlalchemy_platform_repo.py`) implements `PlatformRepository` against PostgreSQL schemas (`platform`, `staging`, `warehouse`, `metadata`) with migrations `01`–`05` and rollbacks (`03`–`05`). Primary (`pipecraft`) and test (`pipecraft_test`) DBs are separated via `use_test_db`.
- **Limitation:** No Alembic migration runner; SQL DDL scripts are applied manually.

### C. ETL Pipeline & Worker (`src/`, `backend/worker/runner.py`)
- **Status:** `IMPLEMENTED AND VERIFIED`
- **Evidence:** `ETLWorker` (`backend/worker/runner.py`) uses `FOR UPDATE OF j SKIP LOCKED` in `claim_next_job()`, `(claim_token, claim_generation)` fencing, `recover_stale_jobs()`, bounded DB outage backoff, `TemporaryDirectory` staging, fenced project execution leases (`src/load/lease_manager.py`), `execute_etl_batch()`, warehouse upserts (`dim_customers`, `dim_products`, `fact_sales`), and quality persistence (`platform.etl_run_source_quality`, `platform.etl_rejected_records`). Verified end-to-end in `PG-01` Phase 4B (`job_id=2`, `run_id=9`).
- **Limitation:** `build_worker_config()` couples worker startup to `JWT_SECRET_KEY` (`P2` `4G4-01`, satisfied when `.env` is configured).

### D. Storage Architecture (`backend/app/storage/`)
- **Status:** `IMPLEMENTED — NEEDS VALIDATION` (Local verified; S3 needs live AWS validation)
- **Evidence:** `StorageBackend` (`base.py`), `LocalStorageBackend` (`local.py` with path-traversal protection and atomic no-overwrite `copy_object`), `S3StorageBackend` (`s3.py` via `boto3`), and lifecycle discovery/quarantine/purge CLI (`src/main.py`).
- **Limitation:** `S3StorageBackend` has not been validated against a live AWS S3 bucket (`STR01-03`).

### E. Frontend (`frontend/src/`)
- **Status:** `IMPLEMENTED — NEEDS VALIDATION`
- **Evidence:** React 19 + TypeScript + Vite (`frontend/package.json`), React Query, `recharts`, `LoginPage.tsx`, `RegisterPage.tsx`, `ProjectsPage.tsx`, `ProjectDetailPage.tsx`, `DashboardPage.tsx`, and Vitest (`npm test`).
- **Limitation:** Live end-to-end UI walkthrough against the PostgreSQL-backed FastAPI server has not yet been executed in `PG-01`.

### F. Security & Operational Readiness
- **Status:** `IMPLEMENTED AND VERIFIED`
- **Evidence:** Fail-fast `JWT_SECRET_KEY` validation in `postgres` mode (`backend/app/config.py`), bounded 64 KB streaming upload with atomic reservation, trusted proxy IP resolution, secret redaction in JSON logs, and illustrative `deploy/nginx/pipecraft.conf` + `deploy/systemd/pipecraft-{api,worker}.service`.

### G. Testing & Quality Assurance (`tests/`, `frontend/src/test/`)
- **Status:** `IMPLEMENTED AND VERIFIED`
- **Evidence:** 21 Python test modules in `tests/` (covering API, PostgreSQL repo, worker `SKIP LOCKED`/supervision, S3/local storage, lifecycle, rate limiting, logging, warehouse, quality, analytics) plus Vitest setup in `frontend/package.json`.

---

## 3. Deployment Readiness by Target

| Target | Readiness | Key Requirements / Gaps |
|---|---|---|
| **1. Local Development** | **Ready** | PostgreSQL `pipecraft` has migrations `03`–`05`; `.env` uses `PLATFORM_PERSISTENCE=postgres`; API + worker + Vite dev server run locally. |
| **2. Portfolio-Grade Hosted** | **Near-Ready** | Needs `Dockerfile` / `docker-compose.yml` (or PaaS Procfile) for API + Worker + Frontend, managed PostgreSQL, and `STORAGE_BACKEND=s3` (or persistent volume). |
| **3. AWS Deployment** | **Pending Infrastructure** | Needs RDS PostgreSQL, S3 bucket + IAM role/policy, EC2/ECS compute for API & worker, Secrets Manager/SSM, and live `S3StorageBackend` smoke test (`STR01-03`). |

---

## 4. Prioritized Gap Register (`P0`–`P3`)

- **P0:** None.
- **P1:**
  1. **`PRA01-P1-01` — Live Frontend-to-PostgreSQL E2E Walkthrough:** Verify the React UI (`Register` -> `Create Project` -> `Upload/Map CSVs` -> `Run ETL` -> `Warehouse Explorer` -> `Data Quality` -> `Analytics`) against the local PostgreSQL-backed API + worker.
  2. **`PRA01-P1-02` — Containerization / Hosted Packaging:** Add `Dockerfile`(s) and `docker-compose.yml` for reproducible portfolio hosting.
- **P2:**
  1. **`4G4-01`:** Decouple `build_worker_config()` from requiring `JWT_SECRET_KEY`.
  2. **`STR01-03`:** Live AWS S3 + IAM validation when AWS infrastructure is provisioned.
- **P3:**
  1. Alembic/automated migration runner (current manual SQL DDL is sufficient for portfolio scope).
  2. Redis-backed distributed rate limiting (unnecessary for single-instance portfolio hosting).

**What Not to Change:** Core ETL engine (`src/`), worker `SKIP LOCKED` + fencing (`backend/worker/runner.py`), `SqlAlchemyPlatformRepository`, and workspace/project isolation.

---

## 5. Recommended Next Milestone

- **Identifier:** `PG-01 Phase 5` (or `UI-01`): **Full-Stack Local E2E Walkthrough (Frontend + API + Worker + PostgreSQL)**
- **Objective:** Verify the React frontend end-to-end against the PostgreSQL-backed FastAPI server and background worker on `pipecraft`.
- **Scope:** Start Vite dev server, FastAPI, and worker locally; execute the full UI flow (register, create project, upload/map `customers`/`products`/`orders`, trigger ETL, inspect Warehouse Explorer, Data Quality, and Analytics); document results.
- **Exclusions:** No AWS provisioning, no schema migrations, no refactoring of ETL/worker core.
- **Acceptance Criteria:** All UI workflows succeed with HTTP 2xx, `fact_sales`/`dim_customers`/`dim_products` and quality metrics render in the UI, and `0` console/500 errors occur.
