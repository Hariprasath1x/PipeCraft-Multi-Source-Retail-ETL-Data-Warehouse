# PipeCraft 2.0 — Phase 4G-4 Independent Worker Resilience & Supervision Audit Report

**Phase:** 4G-4 — `WRK-02` Worker DB Outage Resilience & Process Supervision
**Audit Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `a4da370` (`feat(observability): add structured logging and request correlation`)
**Audit Type:** Read-Only Independent Security, Reliability & Operational Audit
**Final Decision:** **APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

---

## 1. Executive Summary

Phase 4G-4 hardens `ETLWorker.run_forever()` against transient PostgreSQL outages with bounded exponential backoff + jitter, interruptible shutdown waits, connection-pool disposal on disconnect, and an illustrative `systemd` unit template (`deploy/systemd/pipecraft-worker.service`), while preserving all existing `(claim_token, claim_generation)` fencing and `UncertainCommitError` reconciliation invariants.

- **Zero P0 or P1 findings** were discovered.
- **Two P2 (Medium)** and **one P3 (Low)** non-blocking findings were identified.
- Independent test execution confirms **15 passed** (`tests/test_worker_supervision.py` + `tests/test_worker_and_jobs.py`) and **120 passed** across the full Python suite.

---

## 2. Baseline and Scope Verification

- **Branch & Ancestor:** `main` with `a4da370` confirmed as an ancestor of `HEAD`.
- **Phase 4G-4 Files:**
  - Modified: `backend/worker/runner.py` (+107/-1 lines)
  - Created: `deploy/systemd/pipecraft-worker.service`, `tests/test_worker_supervision.py`, `docs/PHASE4G4_WORKER_RESILIENCE.md`
- **Preserved Pre-Existing Files:** `frontend/tsconfig.tsbuildinfo` and pre-existing Phase 2B/4A/4E/4G plan docs remain untouched.

---

## 3. Worker Architecture Findings

Traced execution path in `backend/worker/runner.py`:
`run_forever()` (`:689-747`) -> `run_once()` (`:667-687`) -> `recover_stale_jobs()` (`:280-380`) -> `claim_next_job()` (`:115-174`) -> `process_job()` (`:521-650`) -> `execute_etl_batch()`.

- Transient DB failures in `recover_stale_jobs()`, `claim_next_job()`, or `process_job()`'s DB error-handling propagate to `run_forever()`, which disposes broken pooled sockets (`self._engine.dispose()`), sleeps interruptibly via `self._stop_event.wait(timeout=delay)`, and resets `consecutive_db_failures = 0` upon recovery.
- Retrying `run_once()` does **not** re-execute already-committed ETL work because `claim_next_job()` uses `FOR UPDATE OF j SKIP LOCKED` and `recover_stale_jobs()` reconciles committed runs before claiming.

---

## 4. Retry Classification Assessment

`is_transient_db_error()` (`backend/worker/runner.py:76-99`) classifies:
- **Transient (Retried):** `DisconnectionError`, `InterfaceError`, `TimeoutError` (SQLAlchemy), and `OperationalError` excluding SQLSTATEs `28*` (invalid auth), `42*` (syntax/missing object), `22*` (data error), and `23*` (integrity violation).
- **Permanent (Fail-Fast):** `ProgrammingError`, `DataError`, `IntegrityError`, `NotSupportedError`, auth/syntax `OperationalError`, `JobValidationError`, `JobOwnershipError`, `UncertainCommitError`, and unknown exceptions.
- **Bounds & Jitter:** `compute_backoff_delay()` (`:102-112`) bounds delay to `[0.05, max_seconds]` with positive jitter (`0..jitter_ratio * base`).

---

## 5. Claim-Fencing Assessment

All ownership-sensitive SQL predicates were verified intact:
- `link_job_to_run` (`src/load/metadata_loader.py:171-205`): requires `status = 'queued' AND claim_token = :claim_token AND claim_generation = :claim_generation`.
- `update_job_stage` (`src/load/metadata_loader.py:225-259`): requires `claim_token` + `claim_generation`.
- `complete_job_in_tx` (`src/load/metadata_loader.py:279-324`): requires `claim_token` + `claim_generation`.
- `_requeue_job` (`backend/worker/runner.py:248-278`), `_fail_queued_job_with_run` (`:175-245`), `_read_owned_attempts` (`:504-518`): all require both `claim_token` and `claim_generation`.
- `recover_stale_jobs()` (`:280-380`): skips projects with active `platform.project_execution_locks` and increments `claim_generation` on every recovery transition.

---

## 6. Uncertain-Commit Reconciliation Assessment

- `process_job()` (`backend/worker/runner.py:583-590`) catches `UncertainCommitError` without retrying or marking the job failed.
- `recover_stale_jobs()` (`:295-343`) queries `metadata.etl_pipeline_runs` by `(workspace_id, project_id, run_id)`: if `status = 'success'`, it transitions `etl_jobs` to `'completed'` (`claim_token = NULL`, `claim_generation = claim_generation + 1`) idempotently; if `'running'`, it marks the run `'failed'` and re-queues only when `attempt_count < max_attempts`.

---

## 7. Shutdown Assessment

- `SIGINT`/`SIGTERM` handlers (`backend/worker/runner.py:777-782`) call `worker.stop()` (`_stop_event.set()`).
- Idle workers and workers in DB-outage backoff exit immediately (`0`).
- Active jobs finish their current `run_once()` step cleanly before exiting (`0`); if an active job exceeds `TimeoutStopSec=90` and receives `SIGKILL`, `recover_stale_jobs()` safely recovers it after lease expiry.

---

## 8. `systemd` Assessment

Inspected `deploy/systemd/pipecraft-worker.service:1-45`:
- Runs as dedicated `User=pipecraft`, `Group=pipecraft` with `WorkingDirectory=/opt/pipecraft`, `EnvironmentFile=/etc/pipecraft/pipecraft.env`, zero embedded secrets, `Restart=always`, `RestartSec=5`, `StartLimitIntervalSec=300`, `StartLimitBurst=5`, `KillSignal=SIGTERM`, `TimeoutStopSec=90`, `StandardOutput=journal`, `NoNewPrivileges=true`, `PrivateTmp=true`, `ProtectSystem=strict`, `ReadWritePaths=/opt/pipecraft/data /opt/pipecraft/logs`.
- Unit remains illustrative and was not installed or executed on the host.

---

## 9. Logging Assessment

- Outage warnings (`attempt X/Y`, `delay`, `type(exc).__name__`), recovery info, shutdown messages, and permanent errors are logged via `src/utils/logger.py` (`backend.worker.runner` logger).
- Credentials are not logged in outage messages (only `type(exc).__name__` on transient backoff).
- Worker still emits plain-text logs rather than `backend/app/logging_config.py` JSON logs (documented non-blocking limitation).

---

## 10. Test-Quality Assessment

`tests/test_worker_supervision.py` (8 tests) and `tests/test_worker_and_jobs.py` (7 tests) genuinely test transient recovery, retry-limit exhaustion, permanent error fail-fast, prompt shutdown during backoff/idle/active jobs, real `pipecraft_test` stale `claim_token` and `claim_generation` rejection, `UncertainCommitError` handling, and real `pipecraft_test` `recover_stale_jobs()` reconciliation without duplicate execution. Minor gaps exist for positive jitter bounds (`jitter_ratio > 0`) and `main()` CLI exit codes (`4G4-02`).

---

## 11. Actual Test Results

- `.venv/bin/pytest tests/test_worker_supervision.py tests/test_worker_and_jobs.py -v`: **15 passed, 1 warning in 2.93s**.
- `.venv/bin/pytest -q`: **120 passed, 1 warning in 9.08s**.
- `git diff --check`: Exited `0`.

---

## 12. Findings by Severity

### `4G4-01` — Worker Startup Couples to `JWT_SECRET_KEY` Validation via `get_backend_settings()`
- **Severity:** **P2 (Medium)**
- **Location:** `backend/worker/runner.py:749-759`
- **Actual Behavior:** `build_worker_config()` calls `get_backend_settings()`, which requires `JWT_SECRET_KEY` (`>= 32` chars, non-placeholder) in `postgres` mode even though the worker never signs or verifies JWTs.
- **Reproduction Scenario:** Starting `pipecraft-worker.service` with a DB-only env file missing `JWT_SECRET_KEY` fails at boot and triggers a `Restart=always` crash loop until `StartLimitBurst=5` trips.
- **Impact:** Operational coupling between API auth secrets and worker startup.
- **Required Correction:** Non-blocking — share `/etc/pipecraft/pipecraft.env` between API and worker, or decouple `local_storage_dir` from `BackendSettings` in a future cleanup.

### `4G4-02` — Missing Tests for Positive Jitter Bounds and `main()` Exit Codes
- **Severity:** **P2 (Medium)**
- **Location:** `tests/test_worker_supervision.py:109-114`, `backend/worker/runner.py:762-795`
- **Actual Behavior:** Backoff test uses `jitter_ratio=0.0` only, and `runner.main()` exit code `1` on permanent/exhausted failure is not directly unit-tested.
- **Impact:** Minor test coverage gap.
- **Required Correction:** Non-blocking — add assertions for `0 <= delay <= max_seconds` with `jitter_ratio=0.2` and `main()` exit codes.

### `4G4-03` — `db_retry_max_attempts` Not Exposed via Env/CLI & Counts Initial Attempt
- **Severity:** **P3 (Low)**
- **Location:** `backend/worker/runner.py:70-73, 704-705, 749-759`
- **Actual Behavior:** `consecutive_db_failures >= db_retry_max_attempts` (`10`) sleeps `9` times and raises on the `10`th failure; `build_worker_config()` uses hardcoded `WorkerConfig` defaults rather than env/CLI overrides.
- **Required Correction:** Non-blocking — optional CLI/env configurability if operators need longer outage windows.

---

## 13. Known Limitations

- Worker logs remain plain text (`src/utils/logger.py`) rather than structured JSON.
- `deploy/systemd/pipecraft-worker.service` is illustrative and untested on a live Linux `systemd` host.

---

## 14. Production Safety Confirmation

Production `pipecraft` remains untouched (`8` runs in `metadata.etl_pipeline_runs`, `platform.etl_run_source_quality` is `NULL`); `.env` was not modified; no migrations were run; no commits or pushes were made.

**Final Recommendation: APPROVED WITH NON-BLOCKING RECOMMENDATIONS**
