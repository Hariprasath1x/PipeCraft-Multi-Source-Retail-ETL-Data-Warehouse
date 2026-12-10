# PipeCraft — Storage Lifecycle Operations Runbook (`STR-02`)

**Audience:** Platform / Data Engineers operating PipeCraft storage cleanup, quarantine, recovery, and purge workflows.
**Scope:** Local filesystem (`LocalStorageBackend`) and S3-compatible object storage (`S3StorageBackend`) managed by PipeCraft.
**Note on AWS Readiness:** `S3StorageBackend` and `STR-02` lifecycle operations have been verified against mocked S3 clients and `pipecraft_test`; **live AWS S3 / IAM validation has not yet been executed** and remains a prerequisite before production AWS cutover.

---

## 1. Architecture Overview

PipeCraft stores uploaded datasets and ETL quarantine CSVs under workspace- and project-scoped keys (`workspaces/<ws_id>/projects/<proj_id>/datasets/...` and `.../quarantine/...`), plus temporary worker staging directories (`pipecraft_job_<job_id>_*`) in OS temp space.

The `STR-02` lifecycle subsystem consists of:
- **Storage Abstraction (`backend/app/storage/base.py`, `local.py`, `s3.py`):** Uniform `iter_objects`, `get_metadata`, and `copy_object` across local and S3 backends.
- **Configuration (`backend/app/config.py`, `config/settings.py`):** `StorageSettings.from_env()` loads storage configuration without requiring `JWT_SECRET_KEY`; `Settings.from_env()` loads PostgreSQL configuration.
- **Retention Engine (`backend/app/storage/retention.py`):** Deterministic UTC-aware retention evaluation.
- **Advisory Lock Coordination (`backend/app/storage/coordination.py`):** PostgreSQL session advisory lock (`pg_try_advisory_lock(hashtext('pipecraft_str02_cleanup'))`) preventing concurrent cleanup runners.
- **Read-Only Discovery (`backend/app/storage/discovery.py`):** `LifecycleDiscoveryService` scans storage in bounded batches and queries authoritative PostgreSQL tables (`platform.projects`, `platform.etl_jobs`, `platform.project_execution_locks`, `platform.pending_uploads`, `platform.datasets`, `platform.etl_run_source_quality`, `metadata.etl_pipeline_runs`).
- **Staged Execution (`backend/app/storage/lifecycle.py`):** `StorageLifecycleService` executes `quarantine`, `recover`, and `purge` using sidecar manifests (`lifecycle-quarantine/<original_key>.lifecycle.json`).
- **CLI Entry Point (`src/main.py`):** `python -m src.main cleanup ...`.

---

## 2. Lifecycle State Transitions

```text
DISCOVERED ──(DB Revalidation)──► VERIFIED ──(Copy + Verify + Manifest + Revalidate + Delete Original)──► QUARANTINED
                                                                                                             │
                 ┌────────────────────────(Recovery: Verify Manifest + Copy Back + Verify + Delete Q)────────┤
                 ▼                                                                                           ▼
             RECOVERED                                                           (>= 7d Recovery Window)► ELIGIBLE_FOR_PURGE
                                                                                                             │
                                                                                   (Explicit --purge)────────▼
                                                                                                           PURGED
```

---

## 3. Candidate Classification Reference

| Classification | Meaning | Protected? | Eligible? |
|---|---|---|---|
| `PROTECTED_ACTIVE_JOB` | Project has `queued`, `validating`, `extracting`, `transforming`, `loading` job or active `project_execution_locks` | Yes | Never |
| `PROTECTED_RETRYABLE_JOB` | Project has non-completed job with `attempt_count < max_attempts` | Yes | Never |
| `ACTIVE_REFERENCED` | Unexpired `pending_uploads` or latest `dataset_id` per `(project_id, dataset_type)` in an active project | Yes | Never |
| `UNKNOWN_OWNERSHIP` | Unmanaged key path, workspace/project mismatch, missing project/run row, or missing/invalid sidecar | Yes | Never |
| `ABANDONED_UPLOAD` | Expired `pending_uploads` object | No | After grace window |
| `ORPHAN_UNREFERENCED` | Managed key with no `pending_uploads`, `datasets`, or `etl_run_source_quality` row (e.g. failed TX-2 quarantine CSV) | No | After grace window |
| `FAILED_JOB_ARTIFACT` | Quarantine CSV for a failed pipeline run | No | After failed retention |
| `COMPLETED_ARTIFACT` | Superseded dataset or completed-run quarantine CSV | No | After completed retention |
| `DELETED_PROJECT_OR_RUN_ARTIFACT` | Artifact belonging to a soft-deleted project (`projects.deleted_at IS NOT NULL`) | No | After completed retention |
| `ABANDONED_TEMP_ARTIFACT` | Local `pipecraft_job_<job_id>_*` dir for a terminal job with no active lock | No | After temp grace |
| `QUARANTINED_ARTIFACT` | Payload inside `lifecycle-quarantine/` with valid `.lifecycle.json` manifest | No | After recovery window |

---

## 4. Retention Defaults (`RetentionPolicy`)

| Threshold | Default | Applies To |
|---|---|---|
| `incomplete_upload_grace_hours` | `1` hour | Expired `pending_uploads` (`uploaded_size_bytes` is `NULL` or `>= 0`) |
| `reserved_upload_grace_hours` | `24` hours | Expired in-progress upload reservations (`uploaded_size_bytes = -1`) |
| `unreferenced_grace_hours` | `24` hours | `ORPHAN_UNREFERENCED` objects |
| `temp_dir_grace_hours` | `6` hours | `ABANDONED_TEMP_ARTIFACT` local temp directories |
| `failed_artifact_retention_days` | `14` days | `FAILED_JOB_ARTIFACT` |
| `completed_artifact_retention_days` | `90` days | `COMPLETED_ARTIFACT` / `DELETED_PROJECT_OR_RUN_ARTIFACT` |
| `quarantine_recovery_days` | `7` days | `QUARANTINED_ARTIFACT` before `--purge` |

---

## 5. CLI Command Reference

All commands run via `python -m src.main cleanup`:

| Command | Effect |
|---|---|
| `python -m src.main cleanup --dry-run` | Default read-only discovery & classification report |
| `python -m src.main cleanup --execute` | Quarantine eligible candidates (and clean expired temp dirs) |
| `python -m src.main cleanup --recover --dry-run [--key <orig_key>]` | Preview recovery of quarantined objects |
| `python -m src.main cleanup --recover --execute [--key <orig_key>]` | Restore quarantined objects to original keys |
| `python -m src.main cleanup --purge --dry-run` | Preview quarantined objects past the 7-day recovery window |
| `python -m src.main cleanup --purge --execute` | Permanently delete quarantined objects past the 7-day window |

**Optional Filters & Bounds:**
- `--workspace-id <id>`: Scope operation to one workspace.
- `--page-size <n>`: Bounded storage listing page size (default `100`).
- `--batch-size <n>`: Bounded DB lookup batch size (default `100`).
- `--limit <n>`: Maximum candidates/items to inspect or process.

**Mutually Exclusive Flags:** `--dry-run` vs `--execute`, `--recover` vs `--purge`. `--key` requires `--recover`.
**Exit Codes:** `0` = success, `1` = partial item failure or fatal lock/DB/storage error, `2` = invalid CLI arguments.

---

## 6. Standard Operational Workflows

1. **Dry-Run Inspection (Always First):**
   Run `python -m src.main cleanup --dry-run --limit 200` and review `[ELIGIBLE]`, `[PROTECTED]`, and `[RETAINED]` counts and reasons.
2. **Quarantine Execution:**
   Run `python -m src.main cleanup --execute --limit 200`. Eligible objects are copied to `lifecycle-quarantine/`, verified by size and SHA-256, documented with `.lifecycle.json`, DB-revalidated, and then removed from `workspaces/`.
3. **Recovery Workflow:**
   If a quarantined object is needed, run `python -m src.main cleanup --recover --dry-run --key <original_key>`, verify output, then run `--recover --execute --key <original_key>`.
4. **Purge Workflow:**
   Run `python -m src.main cleanup --purge --dry-run`, confirm only objects past `quarantine_recovery_days` (7 days) are listed, then run `python -m src.main cleanup --purge --execute`.

---

## 7. Lock Contention, Failure Handling & Interrupted-Operation Recovery

- **Lock Contention:** `CleanupAdvisoryLock` calls `pg_try_advisory_lock(hashtext('pipecraft_str02_cleanup'))`. If another cleanup process holds it, the command exits immediately with code `1` (`CleanupLockError`).
- **DB Outage:** Discovery, revalidation, recovery, and purge fail closed (`CleanupLockError` / `DiscoveryDatabaseError`) and perform zero mutations.
- **Interrupted Quarantine:**
  - Crash after copy, before manifest: rerun detects matching SHA-256/size at `quarantine_key`, writes/verifies manifest, and deletes original.
  - Crash after manifest, before original delete: rerun detects verified manifest, revalidates DB, and deletes original.
  - Unrelated object at destination: refuses overwrite (`FAILED`), preserves both copies.
- **Interrupted Recovery:**
  - Crash after restoring original, before removing quarantine: rerun detects identical SHA-256/size at `original_key` and cleans up quarantine + manifest.
  - Unrelated object at `original_key`: refuses overwrite (`FAILED`), preserves quarantine.

---

## 8. Logging, Audit & Backup Considerations

- CLI output and logs (`src/utils/logger.py`) never print credentials, JWT secrets, or file contents.
- Sidecar manifests (`.lifecycle.json`) record `cleanup_execution_id`, timestamps, sizes, SHA-256, and reasons without storing credentials or row data.
- Before running `--purge --execute` in production, ensure standard PostgreSQL backups (`pg_dump`) and S3 bucket versioning/backups are active as defense in depth.

---

## 9. Deployment Guidance (Local vs S3)

- **Local Storage (`STORAGE_BACKEND=local`):** Requires a POSIX filesystem supporting `os.link()` for atomic `overwrite=False` publication. Filesystems without hard-link support fail closed with `StorageError`.
- **S3 Storage (`STORAGE_BACKEND=s3`):** Requires `S3_BUCKET_NAME`, `S3_REGION` (or `AWS_REGION`), and IAM permissions `s3:ListBucket`, `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` scoped to the bucket/prefix.

---

## 10. Security, Workspace Isolation & Known Limitations

- All keys and prefixes are validated against traversal (`..`, `.`, `\`, `\x00`, `//`, leading `/`).
- Workspace filtering scopes both storage prefix listing and DB queries; ownership mismatches fail closed as `UNKNOWN_OWNERSHIP`.
- **Known Limitations:**
  1. **S3 `overwrite=False` check-then-copy:** Protected cooperatively by PipeCraft's PostgreSQL advisory lock; does not protect against external non-PipeCraft writers modifying the same S3 bucket concurrently.
  2. **S3 5 GiB `CopyObject` limit:** Objects > 5 GiB fail fast without modifying source or destination.
  3. **In-memory SHA-256:** `StorageLifecycleService` computes SHA-256 in memory (sized for PipeCraft's CSV uploads).
  4. **Live AWS validation:** Pending AWS infrastructure provisioning (`STR01-03`).
