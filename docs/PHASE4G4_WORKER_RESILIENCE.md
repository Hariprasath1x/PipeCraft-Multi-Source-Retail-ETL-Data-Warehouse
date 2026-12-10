# PipeCraft 2.0 — Phase 4G-4: Worker DB Outage Resilience & Process Supervision (`WRK-02`)

**Baseline:** `a4da370` (`feat(observability): add structured logging and request correlation`)
**Scope:** `WRK-02` only (transient DB outage resilience, ownership/fencing preservation, graceful shutdown, illustrative `systemd` template; not yet committed).

---

## 1. Architecture & Failure Scenarios

The PipeCraft background worker (`backend/worker/runner.py`) polls `platform.etl_jobs` via `ETLWorker.run_once()`:
1. `recover_stale_jobs()` reconciles expired queued claims (`claim_lease_seconds=30`) and stale active-stage jobs (`stale_job_seconds=360`) while respecting active `platform.project_execution_locks`.
2. `claim_next_job()` atomically claims one queued job using `FOR UPDATE OF j SKIP LOCKED`, issuing a new UUID `claim_token` and incrementing `claim_generation`.
3. `process_job()` resolves mapped datasets and invokes `execute_etl_batch()`, which acquires a fenced project execution lease, runs TX 1 (`start_pipeline_run` + `link_job_to_run`), transforms/loads, and commits TX 2 (`complete_pipeline_run` + `complete_job_in_tx`).

Prior to Phase 4G-4, `ETLWorker.run_forever()` had no exception handling around `run_once()`, causing any brief PostgreSQL restart or transient network blip to terminate the worker process immediately.

---

## 2. Retry Classification & Backoff Policy

Implemented in `backend/worker/runner.py` (`is_transient_db_error()`, `compute_backoff_delay()`, `ETLWorker.run_forever()`):

- **Retried (Transient DB Outages):**
  - `sqlalchemy.exc.DisconnectionError`, `InterfaceError`, `TimeoutError`
  - `sqlalchemy.exc.OperationalError` **except** SQLSTATEs `28*` (authentication failure), `42*` (syntax/missing object), `22*` (data error), and `23*` (integrity violation)
- **Not Retried (Permanent / Application Errors):**
  - `ProgrammingError`, `DataError`, `IntegrityError`, `NotSupportedError`, auth/syntax `OperationalError`, `JobValidationError`, `JobOwnershipError`, `UncertainCommitError`, and arbitrary Python exceptions.
  - Permanent errors log immediately and exit non-zero (`main()` returns `1`).
- **Backoff & Bounds:**
  - `WorkerConfig` defaults: `db_retry_initial_seconds=2.0`, `db_retry_max_seconds=30.0`, `db_retry_max_attempts=10`, `db_retry_jitter_ratio=0.2`.
  - Exponential delay `min(max_seconds, initial * 2^(attempt-1))` plus bounded positive jitter (`0..20%`).
  - On each transient failure, `self._engine.dispose()` clears broken pooled sockets, and `self._stop_event.wait(timeout=delay)` sleeps interruptibly.
  - Exceeding `db_retry_max_attempts` consecutive transient failures raises the error so `systemd` restarts the service cleanly.

---

## 3. Claim Ownership & Fencing Guarantees

- All conditional SQL updates (`link_job_to_run`, `update_job_stage`, `complete_job_in_tx`, `_requeue_job`, `_fail_queued_job_with_run`, `_read_owned_attempts`) continue to require `claim_token = :claim_token AND claim_generation = :claim_generation`.
- Outage recovery **never** resets claims indiscriminately: when PostgreSQL reconnects, `recover_stale_jobs()` inspects `platform.etl_jobs` and `platform.project_execution_locks`. If another worker already reclaimed the job (`claim_generation` incremented), the stale worker's updates match 0 rows and raise `JobOwnershipError` without overwriting newer state.

---

## 4. Uncertain Transaction Handling

- If PostgreSQL drops during TX 2 commit, `execute_etl_batch()` raises `UncertainCommitError` (after attempting TX 2 reconciliation).
- `process_job()` catches `UncertainCommitError`, logs it without retrying or marking the job failed, and returns `None`.
- Once PostgreSQL recovers, `recover_stale_jobs()` queries `metadata.etl_pipeline_runs` by `(workspace_id, project_id, run_id)`: if `status = 'success'`, it marks `platform.etl_jobs` `'completed'` without duplicate ETL execution; if `'running'`, it marks the run `'failed'` and re-queues only if `attempt_count < max_attempts`.

---

## 5. Graceful Shutdown Behavior

- `SIGINT` and `SIGTERM` handlers call `worker.stop()` (`_stop_event.set()`).
- **Idle:** `run_forever()` wakes immediately from `_stop_event.wait()` and exits `0`.
- **During DB Outage Backoff:** `_stop_event.wait(timeout=delay)` cancels waiting retries immediately and exits `0`.
- **During Active Job:** `run_once()` completes the active `process_job()` step cleanly before exiting `0`, preserving active job state.

---

## 6. Illustrative `systemd` Template Usage

Provided at `deploy/systemd/pipecraft-worker.service` (not installed on host):
- Dedicated non-root `User=pipecraft`, `Group=pipecraft`.
- `EnvironmentFile=/etc/pipecraft/pipecraft.env` (`chmod 0600`; zero secrets in unit file).
- `Restart=always`, `RestartSec=5`, `StartLimitIntervalSec=300`, `StartLimitBurst=5`.
- `KillSignal=SIGTERM`, `TimeoutStopSec=90`.
- `StandardOutput=journal`, `StandardError=journal`, `NoNewPrivileges=true`, `ProtectSystem=strict`.

---

## 7. Operational Troubleshooting & Limitations

- **Troubleshooting:** Check `journalctl -u pipecraft-worker -f` for `"Transient PostgreSQL outage"`, `"Worker recovered from transient PostgreSQL outage"`, or `"Permanent worker error"`.
- **Known Limitations:**
  - `backend/worker/runner.py` still uses `src/utils/logger.py` plain-text logging rather than `backend/app/logging_config.py` JSON logging.
  - `build_worker_config()` calls `get_backend_settings()`, so `/etc/pipecraft/pipecraft.env` must supply the production `JWT_SECRET_KEY` alongside DB settings.
  - `systemd` template has not been executed on a Linux host (developed/tested on macOS).
