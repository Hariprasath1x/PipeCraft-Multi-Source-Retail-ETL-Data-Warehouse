# PipeCraft — `DAT-02` Phase 3: Production Migration Preparation & Final Go/No-Go Review

**Date:** 2026-12-14
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / HEAD:** `main` at `3b3917c918ad91b37d86bd472b18b106e0c91828`
**Mode:** **READ-ONLY PREPARATION — PRODUCTION MIGRATION WAS NOT EXECUTED**
**Final Decision:** **`CONDITIONAL GO`** *(Preparation complete and consolidated; eligible for separate Phase 4 production execution authorization once a maintenance window, quiescent preflight, and fresh backup/restore validation are completed.)*

---

## 1. Executive Summary

This document is the single consolidated execution plan, preflight specification, post-migration validation, recovery decision tree, and Go/No-Go checklist for applying:
- Migration `04`: `sql/ddl/04_worker_claim_ownership.sql`
- Migration `05`: `sql/ddl/05_data_quality_persistence.sql`

to `pipecraft`. **No production migration, schema change, `.env` edit, or service restart was performed.**

---

## 2. Baseline & Environment Verification (Verified Facts)

- **Git State:** `main` at `3b3917c918ad91b37d86bd472b18b106e0c91828`, preserving pre-existing `M frontend/tsconfig.tsbuildinfo` and untracked docs.
- **PostgreSQL Tools:** `psql`, `pg_dump`, and `pg_restore` `16.15 (Homebrew)`.
- **Database Migration States (Read-Only):**
  - `pipecraft` (target): `16` tables, `has_m04=false`, `has_m05=false` (Migration `03` only), `0` active connections, `0` active PipeCraft OS processes.
  - `pipecraft_test` (test): `18` tables, `has_m04=true`, `has_m05=true`.
  - `pipecraft_dat02_rehearsal` (disposable rehearsal): `18` tables, `has_m04=true`, `has_m05=true`.
- **Existing Rehearsal Backup:** `/Users/hariprasathc/pipecraft_backups/dat02_rehearsal/pipecraft_pre_dat02.dump` (`77K`, SHA-256 `b6e95cdc69885eb84732fd2456c2c0a48df5edf729a5c2b7b1826f87536b3eb8`, `140` `pg_restore --list` lines).

---

## 3. Backup, Restore & Parity Validation (`PROPOSED — PHASE 4 ONLY`)

`pipecraft_pre_dat02.dump` is historical Phase 1 evidence only. In Phase 4, **all database writers (API, workers, CLI, external clients) must be quiesced (Section 5) before capturing the source baseline and taking the fresh `pg_dump -Fc`**, ensuring both represent the exact same quiescent state. `pg_restore --list` only checks archive readability; a full restore into a separate disposable database (`pipecraft_dat02_prod_restore_check`, distinct from `pipecraft` and `pipecraft_test`) is mandatory:

```bash
# PROPOSED — PHASE 4 ONLY (Do not execute during Phase 3; explicit Phase 4 authorization required.)
set -euo pipefail

BACKUP_DIR="$HOME/pipecraft_backups/dat02_prod"
BACKUP_FILE="$BACKUP_DIR/pipecraft_pre_m04_m05.dump"
RESTORE_DB="pipecraft_dat02_prod_restore_check"

mkdir -p "$BACKUP_DIR"
if [ -e "$BACKUP_FILE" ]; then
  echo "ABORT: Backup file already exists at $BACKUP_FILE; never overwrite." >&2
  exit 1
fi
if ! RESTORE_DB_EXISTS=$(psql -X -v ON_ERROR_STOP=1 -At -d postgres \
  -c "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = '$RESTORE_DB');"); then
  echo "ABORT: Could not verify whether disposable restore DB exists." >&2
  exit 1
fi

case "$RESTORE_DB_EXISTS" in
  f|false|0)
    ;;
  t|true|1)
    echo "ABORT: Disposable restore DB '$RESTORE_DB' already exists." >&2
    exit 1
    ;;
  *)
    echo "ABORT: Unexpected result while checking restore DB existence: '$RESTORE_DB_EXISTS'." >&2
    exit 1
    ;;
esac

# 0. Repeat Query 0 immediately before baseline & backup; abort if any non-operator session exists
NON_OP_COUNT=$(psql -X -v ON_ERROR_STOP=1 -At -d pipecraft -c "SELECT count(*) FROM pg_stat_activity WHERE datname = 'pipecraft' AND pid <> pg_backend_pid();")
if [ "$NON_OP_COUNT" -ne 0 ]; then
  echo "ABORT: $NON_OP_COUNT non-operator PostgreSQL session(s) still connected to pipecraft." >&2
  exit 1
fi

# 1. Capture quiescent source baseline (all 16 base tables: inventory, row counts, length-prefixed canonical row_to_json MD5)
# Note: query_to_xml(..., tableforest=true, '') emits <row>...</row> root elements, so XPath is /row/cnt/text() and /row/h/text().
PARITY_SQL="
WITH raw_stats AS (
  SELECT format('%I.%I', t.table_schema, t.table_name) AS tbl,
         (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', t.table_schema, t.table_name), false, true, '')))[1]::text::bigint AS row_count,
         (xpath('/row/h/text()', query_to_xml(format('SELECT md5(string_agg(length(row_to_json(r)::text)::text || '':'' || row_to_json(r)::text, ''|'' ORDER BY row_to_json(r)::text)) AS h FROM %I.%I r', t.table_schema, t.table_name), false, true, '')))[1]::text AS raw_md5
  FROM information_schema.tables t
  WHERE t.table_type = 'BASE TABLE'
    AND t.table_schema IN ('metadata', 'platform', 'staging', 'warehouse')
  ORDER BY t.table_schema, t.table_name
)
SELECT tbl,
       row_count,
       CASE
         WHEN row_count = 0 THEN 'EMPTY'
         WHEN raw_md5 IS NULL THEN ('MISSING_CHECKSUM_FOR_' || tbl)::int::text
         ELSE raw_md5
       END AS row_md5
FROM raw_stats;"

SRC_PARITY="$BACKUP_DIR/source_parity.txt"
RST_PARITY="$BACKUP_DIR/restore_parity.txt"
psql -X -v ON_ERROR_STOP=1 -At -F '|' -d pipecraft -c "$PARITY_SQL" > "$SRC_PARITY"

# 2. Take fresh backup and verify archive readability (fail on any error)
pg_dump -Fc -d pipecraft -f "$BACKUP_FILE"
ls -lh "$BACKUP_FILE"
shasum -a 256 "$BACKUP_FILE"
pg_restore --list "$BACKUP_FILE" > /dev/null

# 3. Create disposable DB and restore (aborts immediately on failure; never runs comparison after failed restore)
createdb "$RESTORE_DB"
pg_restore --no-owner --no-privileges --exit-on-error -d "$RESTORE_DB" "$BACKUP_FILE"

# 4. Run identical parity query against $RESTORE_DB and fail NO-GO on any mismatch
psql -X -v ON_ERROR_STOP=1 -At -F '|' -d "$RESTORE_DB" -c "$PARITY_SQL" > "$RST_PARITY"
if ! diff -u "$SRC_PARITY" "$RST_PARITY"; then
  echo "NO-GO: Source and restored database parity mismatch!" >&2
  exit 1
fi
echo "PARITY_VERIFIED: 100% match across all base tables."
```

If `pg_restore` fails partway through, **do not** run comparison queries; drop/recreate only after preserving failure logs, and keep production migration **NO-GO**. Any mismatch in `table_inventory`, row counts, or canonical `row_to_json` MD5 checksums is an automatic **NO-GO**.

### Isolated `PARITY_SQL` `TEMP`-Table Test Evidence (Executed on `postgres`, Zero Production/Test DBs Touched)
*(Note: These isolated `TEMP`-table tests validate `PARITY_SQL` logic only; production backup/restore validation remains **PENDING** Phase 4.)*

| Case | Fixture | Expected | Actual Result |
|---|---|---|---|
| 1. Non-empty & 4. Embedded delimiter | `t_nonempty`: `(1, 'a\|b')`, `(2, 'c')` | `cnt=2`, deterministic MD5 | Exit `0`, `cnt=2`, `row_md5=94fbf8dd4fa80ae85bb1ef3b567e3f70` |
| 2. Empty table | `t_empty`: `0` rows | `cnt=0`, `'EMPTY'` | Exit `0`, `cnt=0`, `row_md5=EMPTY` |
| 3. Duplicate multiplicity | `t_dup`: `(1, 'a\|b')` x2, `(2, 'c')` | `cnt=3`, distinct MD5 | Exit `0`, `cnt=3`, `row_md5=47a002c508ed02520e5a6466f637b63f` |
| 5. Changed row | `t_changed`: `(1, 'a\|b')`, `(2, 'd')` | `cnt=2`, different MD5 | Exit `0`, `cnt=2`, `row_md5=efbe529814f7b946433d85a600522bf1` |
| 6. Deliberate missing checksum | `t_forced_null`: `row_count=2`, `raw_md5=NULL` | Non-zero exit (fail closed) | Exit `1`, `ERROR: invalid input syntax for type integer: "MISSING_CHECKSUM_FOR_t_forced_null"` |

---

## 4. Maintenance Window & Service Coordination (Proposed Future Sequence)

1. Announce maintenance window and block external job submissions (Nginx `503` or stop `pipecraft-api.service`).
2. Stop worker (`sudo systemctl stop pipecraft-worker.service` or verify zero local `uvicorn` / `backend.worker.runner` / `src.main` processes).
3. Stop API (`sudo systemctl stop pipecraft-api.service`). Note: Nginx `503` only blocks HTTP/API traffic and does **not** block direct PostgreSQL clients (`psql`, CLI, external scripts). To prevent **all** non-operator reconnects to `pipecraft` during maintenance without blocking unrelated databases:
   - Confirm the production operator role, client CIDRs, auth methods, and `pg_hba.conf` path in Phase 4.
   - Place temporary top-of-file `pg_hba.conf` rules scoped to `pipecraft` **before** existing permissive rules (PostgreSQL evaluates HBA rules sequentially and applies the **first** matching rule):
     1. Explicitly allow only the verified operator role through its intended connection path (`local` Unix-domain socket and/or `host` TCP).
     2. Immediately below, add database-specific `reject` rules for `pipecraft` covering `all` other roles across `local` (Unix-domain socket) and `host` (both IPv4 `0.0.0.0/0` and IPv6 `::/0` TCP paths), ensuring no earlier rule provides a bypass.
   - Reload PostgreSQL (`SELECT pg_reload_conf();`) and verify:
     - `SELECT * FROM pg_hba_file_rules WHERE error IS NOT NULL;` returns `0` rows, and inspect ordered `pg_hba_file_rules` (`SELECT rule_number, type, database, user_name, address, auth_method FROM pg_hba_file_rules ORDER BY rule_number;`). Note: `pg_hba_file_rules` reports **file contents**, not whether the running server loaded them; zero parsing errors and `pg_reload_conf()` are necessary but **insufficient** to prove runtime enforcement.
     - **Runtime verification (Phase 4 only):**
       - Verify the intended operator connection still works through its approved path without terminating the operator's existing session.
       - Attempt new connections to `pipecraft` using an existing verified non-operator login role (never create roles or hardcode/print credentials) across each reachable path—`local` (Unix-domain socket), IPv4 TCP, and IPv6 TCP—and confirm rejection is attributable to the active HBA `reject` policy (not an incorrect password, missing privilege, or network error). If a path is unavailable, record it as unverified and keep its gate **PENDING**.
     - Note explicitly that `pg_reload_conf()` does **not** terminate existing connections, so run **Query 0** (Section 5) after reload and again immediately before Section 3 baseline/backup.
4. Execute **all Section 5 preflight queries** on `pipecraft` and confirm every gate passes.
5. Execute **Section 3** quiescent baseline, fresh `pg_dump -Fc`, and disposable restore parity validation.
6. Apply Migration `04` then Migration `05` (**Section 6**).
7. Run **Section 7** post-migration validation.
8. Start services (`sudo systemctl start pipecraft-api.service pipecraft-worker.service` when in `postgres` mode) and re-enable traffic after `/api/v1/health/ready` returns `200`.

---

## 5. Authoritative Active-Job, Lock & Connection Preflight (Read-Only)

### Job-State & Retryability Classification (Verified in `backend/worker/runner.py:128, 261-325`)
- `_requeue_job()` transitions retryable jobs back to `status = 'queued'`. `status = 'failed'` is **terminal** (not auto-retried by `claim_next_job()`, even if `attempt_count < max_attempts`).
- `status = 'queued'` with `worker_heartbeat_at IS NOT NULL` indicates a claimed/stale job.
- `platform.project_execution_locks` is independent of `etl_jobs.status` (CLI runs also acquire project leases).

### Job, Lock & Upload Preflight Queries (A–F, M03-Compatible)
- **A. Actively executing jobs** (`0` rows required):
  ```sql
  SELECT job_id, workspace_id, project_id, status, current_stage, worker_heartbeat_at
  FROM platform.etl_jobs
  WHERE status IN ('validating', 'extracting', 'transforming', 'loading');
  ```
- **B. Unclaimed queued jobs** (`0` rows required):
  ```sql
  SELECT job_id, workspace_id, project_id, attempt_count, max_attempts, created_at
  FROM platform.etl_jobs
  WHERE status = 'queued' AND worker_heartbeat_at IS NULL;
  ```
- **C. Terminal failed jobs** (informational; does **not** block migration):
  ```sql
  SELECT job_id, workspace_id, project_id, attempt_count, max_attempts, finished_at
  FROM platform.etl_jobs
  WHERE status = 'failed' AND attempt_count < max_attempts;
  ```
- **D. Queued jobs with unresolved/stale claim (`worker_heartbeat_at IS NOT NULL`)** (`0` rows required):
  ```sql
  SELECT job_id, workspace_id, project_id, status, worker_heartbeat_at
  FROM platform.etl_jobs
  WHERE status = 'queued' AND worker_heartbeat_at IS NOT NULL;
  ```
- **E. Active project execution locks** (`0` rows required):
  ```sql
  SELECT project_id, workspace_id, owner_type, fencing_token, expires_at
  FROM platform.project_execution_locks
  WHERE expires_at > NOW();
  ```
- **F. In-flight pending uploads (`uploaded_size_bytes = -1`)** (`0` rows required):
  ```sql
  SELECT upload_token, workspace_id, project_id, expires_at
  FROM platform.pending_uploads
  WHERE uploaded_size_bytes = -1 AND expires_at > NOW();
  ```

### Database Connection & Lock Preflight Queries (0–5)
`src/db/connection.py:14-54` does **not** set `application_name`, so non-operator sessions are identified by `datname = 'pipecraft' AND pid <> pg_backend_pid()` (excluding only the operator's `psql` session). **All** API, worker, CLI, and external writers must be stopped/blocked from reconnecting (via `systemctl stop`, Nginx `503`, and confirming zero `uvicorn`/`backend.worker.runner`/`src.main` OS processes) before running Section 3:

```sql
-- Query 0: ALL non-operator sessions including idle pooled connections (0 rows required)
SELECT pid, usename, state, backend_type, left(query, 80) AS query
FROM pg_stat_activity
WHERE datname = 'pipecraft' AND pid <> pg_backend_pid();

-- Query 1: Non-operator active sessions (0 rows required)
SELECT pid, usename, state, wait_event_type, NOW() - query_start AS query_age, left(query, 80) AS query
FROM pg_stat_activity
WHERE datname = 'pipecraft' AND pid <> pg_backend_pid() AND state = 'active';

-- Query 2: Idle-in-transaction and aborted idle-in-transaction sessions (0 rows required)
SELECT pid, usename, state, NOW() - xact_start AS xact_age, left(query, 80) AS query
FROM pg_stat_activity
WHERE datname = 'pipecraft' AND pid <> pg_backend_pid()
  AND state IN ('idle in transaction', 'idle in transaction (aborted)');

-- Query 3: Long-running transactions > 5s (0 rows required)
SELECT pid, usename, state, NOW() - xact_start AS xact_age, left(query, 80) AS query
FROM pg_stat_activity
WHERE datname = 'pipecraft' AND pid <> pg_backend_pid()
  AND xact_start IS NOT NULL AND NOW() - xact_start > interval '5 seconds';

-- Query 4: Granted locks held by other sessions (any lock on etl_jobs/projects/etl_pipeline_runs blocks DDL)
SELECT l.pid, n.nspname || '.' || c.relname AS relation, l.locktype, l.mode, a.state, left(a.query, 80) AS query
FROM pg_locks l
JOIN pg_stat_activity a ON a.pid = l.pid
LEFT JOIN pg_class c ON c.oid = l.relation
LEFT JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE a.datname = 'pipecraft' AND l.pid <> pg_backend_pid() AND l.granted;

-- Query 5: Ungranted locks and blocking PIDs (0 rows required)
SELECT l.pid AS blocked_pid, pg_blocking_pids(l.pid) AS blocking_pids,
       l.locktype, l.mode, a.state, left(a.query, 80) AS query
FROM pg_locks l
JOIN pg_stat_activity a ON a.pid = l.pid
WHERE a.datname = 'pipecraft' AND l.pid <> pg_backend_pid() AND NOT l.granted;

-- Query 6: Prepared transactions (0 rows required; prepared xacts can hold locks without appearing in pg_stat_activity)
SELECT gid, prepared, owner, database
FROM pg_prepared_xacts
WHERE database = 'pipecraft';
```

---

## 6. Migration Execution Sequence (Proposed Future Operation)

1. `psql -X -v ON_ERROR_STOP=1 -d pipecraft -f sql/ddl/04_worker_claim_ownership.sql`
2. `psql -X -v ON_ERROR_STOP=1 -d pipecraft -f sql/ddl/05_data_quality_persistence.sql`

Both scripts are wrapped in `BEGIN; ... COMMIT;` and use `IF NOT EXISTS` (`ADD COLUMN IF NOT EXISTS`, `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`). Migration `04` must run before `05` because `05` references `platform.etl_jobs(job_id)` and `verify_schema_ready()` checks `04` before `05`.

---

## 7. Post-Migration Validation Plan

Separate three distinct validation concerns:
1. **Pre-migration backup-to-restore parity:** Verified in Section 3 across all 16 M03 base tables before running any DDL.
2. **Post-migration schema validation (Read-Only):** Verify `18` tables, `platform.etl_jobs.claim_token` + `claim_generation`, `idx_etl_jobs_claim_lookup`, `platform.etl_run_source_quality`, and `platform.etl_rejected_records`.
3. **Post-migration preservation of pre-existing business data (Read-Only):**
   - `04_worker_claim_ownership.sql:8-13` alters **only** `platform.etl_jobs` (`ADD COLUMN claim_token`, `claim_generation`).
   - `05_data_quality_persistence.sql:7-55` creates **only** `platform.etl_run_source_quality` and `platform.etl_rejected_records` with FK references (`lines 12, 22, 25, 45, 48`) to `platform.etl_jobs`, `platform.projects`, and `metadata.etl_pipeline_runs` — it does **not** alter columns or rows of those referenced tables.
   - Therefore, do **not** compare full `row_to_json` of `platform.etl_jobs` against pre-migration (verify its row count unchanged). All other 15 pre-existing M03 base tables (`metadata.etl_pipeline_runs`, `metadata.etl_watermarks`, `platform.audit_logs`, `platform.datasets`, `platform.pending_uploads`, `platform.project_execution_locks`, `platform.projects`, `platform.users`, `platform.workspaces`, `staging.stg_customers`, `staging.stg_orders`, `staging.stg_products`, `warehouse.dim_customers`, `warehouse.dim_products`, `warehouse.fact_sales`) have unchanged row shapes and values, so their row counts **and** length-prefixed `row_to_json` MD5 checksums must match pre-migration.
- **Application (Read-Only on `pipecraft`):** `SqlAlchemyPlatformRepository(engine).verify_schema_ready()`, `GET /api/v1/health/ready` (when in `postgres` mode), `list_quality_runs()`, `get_quality_run()`, `list_rejected_records()`. Mutating `claim_next_job()` / synthetic writes must only run on `pipecraft_test` or disposable rehearsal DBs.

---

## 8. Recovery Decision Tree

**PROHIBITED:** Never run `04_rollback_*` or `05_rollback_*` as the default recovery mechanism after live platform writes begin (`DAT02-P2-02`).

- **Case A (Backup/Restore Validation Fails):** Do not start migration; postpone maintenance window.
- **Case B (Migration `04` Fails):** `BEGIN; ... COMMIT;` rolled back `04`; keep workers stopped, inspect `psql` error, retry or restore from `pg_dump`.
- **Case C (`04` Succeeds, `05` Fails):** Keep API/workers stopped; inspect `05` error, retry `05` if transient or restore from `pg_dump -Fc`.
- **Case D (Migrations Succeed, Readiness Fails):** Keep traffic disabled; inspect `verify_schema_ready()` and `.env` (`JWT_SECRET_KEY >= 32` chars in `postgres` mode); fix config or restore from `pg_dump`.
- **Case E (Post-Migration Data Validation Fails):** Stop all operations, preserve logs/evidence, and restore from `pg_dump -Fc`.

---

## 9. Production Go/No-Go Checklist

| Requirement | Status | Evidence / Gate |
|---|---|---|
| Migration `04` & `05` rehearsal | **PASS** | `DAT-02` Phase 1 & Phase 2 (`pipecraft_dat02_rehearsal`) |
| Historical rehearsal backup | **PASS** | `pipecraft_pre_dat02.dump` (`77K`, SHA-256 verified) |
| Active jobs classified using actual retry semantics | **PASS** | Verified in `backend/worker/runner.py` |
| Maintenance window & service shutdown | **PENDING** | Confirm in Phase 4 |
| Preflight A, B, D, E, F (active/queued/stale-claim/locks/uploads) | **PENDING** | Re-run Section 5 Queries A–F in Phase 4 (`0` rows) |
| Connection Query 0: zero non-operator sessions (including idle) | **PENDING** | Re-run Query 0 in Phase 4 (`0` rows) |
| Connection Query 1: non-operator active sessions | **PENDING** | Re-run Query 1 in Phase 4 (`0` rows) |
| Connection Query 2: idle-in-transaction / aborted sessions | **PENDING** | Re-run Query 2 in Phase 4 (`0` rows) |
| Connection Query 3: long-running transactions (`> 5s`) | **PENDING** | Re-run Query 3 in Phase 4 (`0` rows) |
| Connection Query 4: granted locks on `etl_jobs`/`projects`/`etl_pipeline_runs` | **PENDING** | Re-run Query 4 in Phase 4 (`0` rows on DDL targets) |
| Connection Query 5: ungranted locks & blocking PIDs | **PENDING** | Re-run Query 5 in Phase 4 (`0` rows) |
| Connection Query 6: prepared transactions (`pg_prepared_xacts`) | **PENDING** | Re-run Query 6 in Phase 4 (`0` rows) |
| `pg_hba_file_rules` parsing (`0` errors) & ordered rule inspection | **PENDING** | Inspect `pg_hba_file_rules` in Phase 4 |
| Operator connection succeeds through approved path | **PENDING** | Verify in Phase 4 after `pg_reload_conf()` |
| Non-operator `local` (Unix socket) connection rejected by HBA | **PENDING** | Runtime test in Phase 4 (keep PENDING if unavailable) |
| Non-operator IPv4 TCP connection rejected by HBA | **PENDING** | Runtime test in Phase 4 (keep PENDING if unavailable) |
| Non-operator IPv6 TCP connection rejected by HBA | **PENDING** | Runtime test in Phase 4 (keep PENDING if unavailable) |
| Query 0 re-verified after `pg_reload_conf()` & before backup | **PENDING** | Confirm `0` non-operator sessions in Phase 4 |
| Fresh `pg_dump -Fc`, checksum & `pg_restore --list` | **PENDING** | Execute Section 3 in Phase 4 |
| Disposable `pg_restore` & automated `diff -u` 16-table parity | **PENDING** | Execute Section 3 in Phase 4 |
| Post-migration schema & business-data preservation validation | **PENDING** | Execute Section 7 in Phase 4 |
| Linux deployment validation (`nginx -t`, `systemd-analyze verify`) | **PENDING** | Required only for Linux host deployment (`CFG-02`) |
| Explicit Phase 4 production authorization | **PENDING** | Required from user |

**Final Decision:** **`CONDITIONAL GO`** — Runbook consolidated; Phase 4 execution remains gated on explicit user authorization and completion of every **PENDING** maintenance-window prerequisite.

---

## 10. Explicit Statement

**Migrations `04` and `05` were NOT executed against `pipecraft`.** `pipecraft`, `pipecraft_test`, `pipecraft_dat02_rehearsal`, `/Users/hariprasathc/pipecraft_backups/dat02_rehearsal/pipecraft_pre_dat02.dump`, `.env`, and all migration SQL files remain unchanged.
