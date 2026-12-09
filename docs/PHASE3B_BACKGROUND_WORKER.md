# PipeCraft Phase 3B — Background Worker & Asynchronous ETL Job Execution

**Status**: Implemented and verified against `pipecraft_test`.
**Important**: Production `PLATFORM_PERSISTENCE` in `.env` remains `memory`; production `pipecraft` has **not** been modified.

---

## 1. Job Lifecycle

`platform.etl_jobs` enforces the exact status set:
- Active / in-progress states: `queued`, `validating`, `extracting`, `transforming`, `loading`
- Terminal states: `completed`, `failed`

Schema constraints enforced in PostgreSQL:
- `uq_etl_jobs_one_active_per_project`: Allows at most one active job (`status IN ('queued', 'validating', 'extracting', 'transforming', 'loading')`) per `project_id`. Duplicate submission returns HTTP `409 Conflict`.
- `chk_etl_jobs_queued_run`: Guarantees `run_id IS NULL` while `status = 'queued'`, and `run_id IS NOT NULL` for all non-queued statuses.
- `fk_etl_jobs_run_same_project`: Composite foreign key `(workspace_id, project_id, run_id) -> metadata.etl_pipeline_runs(workspace_id, project_id, run_id)` prevents cross-project run linkage.

---

## 2. Worker Architecture & Atomic Claiming

`backend/worker/runner.py` runs as an independent Python process (`python -m backend.worker.runner`), decoupled from the FastAPI HTTP request lifecycle:

- **Atomic Claim (`claim_next_job`)**:
  - Uses a short-lived transaction with `SELECT j.job_id FROM platform.etl_jobs j WHERE j.status = 'queued' AND (j.worker_heartbeat_at IS NULL OR j.worker_heartbeat_at < NOW() - make_interval(secs => :claim_lease_seconds)) AND NOT EXISTS (SELECT 1 FROM platform.project_execution_locks pel WHERE pel.project_id = j.project_id AND pel.expires_at > NOW()) ORDER BY j.created_at ASC, j.job_id ASC FOR UPDATE OF j SKIP LOCKED LIMIT 1`.
  - Persists a fresh `claim_token` (`uuid4().hex`), increments `claim_generation = claim_generation + 1`, and sets `worker_heartbeat_at = NOW()` **without** incrementing `attempt_count`.
  - `attempt_count` is incremented only in `link_job_to_run()` inside TX 1 *after* `acquire_project_lease()` succeeds, so temporary project-lock contention never exhausts ETL retries.
  - Every subsequent job state transition (`link_job_to_run`, `update_job_stage`, `complete_job_in_tx`, `_requeue_job`, `_fail_queued_job_with_run`) verifies `(claim_token, claim_generation)` and raises `JobOwnershipError` (or returns `False`) if a newer worker has reclaimed the job. `recover_stale_jobs` invalidates obsolete claims by clearing `claim_token = NULL` and incrementing `claim_generation`.
  - Additive schema migration `sql/ddl/04_worker_claim_ownership.sql` (and `sql/ddl/04_rollback_worker_claim_ownership.sql`) adds `claim_token` and `claim_generation` on `pipecraft_test` only (`pipecraft` production remains unmigrated for 04).
- **Bounded Polling & Graceful Shutdown (`ETLWorker`)**:
  - Polls on `poll_interval_seconds` (default `2.0s`), handles `SIGINT` / `SIGTERM` via a `threading.Event`, and supports `--once` and `--test-db`.

---

## 3. Lease, Fencing & ETL Invocation

1. **Dataset Validation (`_resolve_job_inputs`)**: Resolves the latest `customers` and `orders` (plus optional `products`) datasets from `platform.datasets` scoped by `(workspace_id, project_id)` and verifies `status == 'mapped'` and file presence in storage. Invalid jobs transition to `failed` via `_fail_queued_job_with_run` (creating a `failed` run row to satisfy `chk_etl_jobs_queued_run`).
2. **ETL Service Invocation (`execute_etl_batch`)**:
   - Passes `workspace_id`, `project_id`, `mode` (`full` or `incremental`), `owner_type="worker"`, `job_id`, CSV paths, and column mappings directly to `src/services/etl_service.py:execute_etl_batch()`.
   - **TX 1**: Acquires fenced `platform.project_execution_locks` (`owner_type='worker'`), creates `metadata.etl_pipeline_runs`, and calls `link_job_to_run(..., stage='extracting')`.
   - **Heartbeat**: Dedicated `_LeaseHeartbeatThread` renews the project lease periodically using its own short-lived connections.
   - **TX 2**: Verifies fencing via `assert_lease_held_in_tx` (`SELECT ... FOR SHARE`), loads staging and star-schema warehouse tables, updates project watermarks, marks `etl_pipeline_runs` `'success'`, calls `complete_job_in_tx(..., status='completed')`, and releases the project lease atomically.

---

## 4. Retry & Crash Recovery Policy

- **Stale Job Recovery (`recover_stale_jobs`)**:
  - Runs before each poll cycle to detect jobs stuck in active stages past `stale_job_seconds` (default `360s` > `300s` lease TTL) or expired queued claims.
  - Skips recovery if an unexpired `platform.project_execution_locks` row exists for the project.
  - Inspects `metadata.etl_pipeline_runs.status`:
    - `success`: Reconciles `platform.etl_jobs` to `completed` without re-running ETL.
    - `running` (lease expired before TX 2 commit): Marks the run `failed` and either re-queues the job (`attempt_count < max_attempts`) or marks it `failed` permanently (`attempt_count >= max_attempts`).
- **Uncertain Commit Safety**: If `execute_etl_batch()` raises `UncertainCommitError`, the worker logs the uncertain state and does **not** mark the job `failed` or blindly retry it.

---

## 5. API & Frontend Integration

- `POST /api/v1/projects/{project_id}/jobs`: Validates mapped datasets, creates a queued `etl_jobs` row, records `job.submitted` in `platform.audit_logs`, and returns `201 Created` (`JobResponse`) immediately.
- `GET /api/v1/projects/{project_id}/jobs` & `GET /api/v1/projects/{project_id}/jobs/{job_id}`: Project-scoped execution history and status polling.
- `GET /api/v1/projects/{project_id}` & `GET /api/v1/dashboard/summary`: Now surface real persisted `last_run_status`, `last_run_at`, and aggregated workspace run counts/recent runs.
- Frontend `JobRunsPanel` (`frontend/src/components/jobs/JobRunsPanel.tsx`) connects to `ProjectDetailPage` (`Pipeline Runs` tab), supports `incremental`/`full` submission, and polls every `3s` while jobs are active, stopping automatically on terminal states.

---

## 6. Verification Results

- **Python Pytest Suite (`.venv/bin/pytest`)**: **59 passed, 1 warning in 4.19s** (including 7 PostgreSQL worker/job integration tests in `tests/test_worker_and_jobs.py` on `pipecraft_test`: API auth + worker E2E, concurrent `SKIP LOCKED` claiming, stale job recovery/retry limits, `UncertainCommitError` + invalid dataset handling, stale claim ownership rejection vs Worker B completion, active project-lease contention preserving `attempt_count`, and genuine execution failures honoring `max_attempts`).
- **CLI Incremental Regression (`pipecraft_test`)**: `DB_NAME=pipecraft_test .venv/bin/python -m src.main run --mode incremental` completed `run_id=1` (`status=success`).
- **Frontend (`frontend/`)**: `npm run build` (`2.12s`), `npm run lint` (`0` errors), `npm test` (**6 passed** across 2 test files).
- **Production `pipecraft` DB**: Untouched (`prod_runs=8`, `prod_max_run=8`).

---

## 7. Known Limitations

- Worker file resolution currently reads from `LocalStorageBackend`; private S3 object download to temporary worker storage will be added with AWS S3 integration.
- Mid-flight job cancellation is intentionally omitted because `execute_etl_batch()` does not support safe cooperative mid-step abort.
- Project `Data Quality`, `Warehouse`, and `Analytics` tabs remain reserved for Phase 4.
