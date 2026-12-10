# PipeCraft — `STR-02` Phase 1 Implementation Report

**Phase:** `STR-02` Phase 1 — Storage Lifecycle Abstraction
**Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `c514582f09d54c6e2460a982fa0e5e7f2e57aad6` (`feat(storage): add S3 backend and decouple ETL worker`)
**Status:** **Completed — Ready for Review (No Commit/Push Performed)**

---

## 1. Files Changed

### Modified
- `backend/app/storage/base.py` — Added `StorageConflictError`, `StoredObjectSummary`, `StorageBackend.validate_storage_prefix()`, and abstract methods `iter_objects()`, `get_metadata()`, and `copy_object()`.
- `backend/app/storage/local.py` — Implemented `iter_objects()`, `get_metadata()`, and `copy_object()` on `LocalStorageBackend`.
- `backend/app/storage/s3.py` — Implemented `_normalize_utc_datetime()`, `iter_objects()`, `get_metadata()`, and `copy_object()` on `S3StorageBackend`.
- `backend/app/config.py` — Added `StorageSettings` and reused it inside `BackendSettings.from_env()`.

### Created
- `tests/test_storage_lifecycle.py` — Added 33 unit and isolation tests covering local and mocked S3 lifecycle operations, security boundaries, failure handling, and config isolation.
- `docs/STR02_PHASE1_IMPLEMENTATION_REPORT.md` — This implementation report.

---

## 2. Interface Changes (`backend/app/storage/base.py`)

- **`StorageConflictError(StorageError, FileExistsError)`**: Raised when `copy_object(..., overwrite=False)` encounters an existing destination object.
- **`StoredObjectSummary`**: Frozen dataclass containing:
  - `storage_key: str`
  - `size_bytes: int`
  - `last_modified: datetime | None` — Timezone-aware UTC `datetime` when provided by the backend, or `None` if unavailable (never fabricated).
  - `is_directory: bool = False` — `False` for object entries; `iter_objects()` only yields object entries for consistent local/S3 semantics.
- **`StorageBackend.validate_storage_prefix(prefix: str) -> str`**:
  - Allows `""` (backend root/prefix).
  - Rejects non-strings, `\x00`, `\`, leading `/`, `//`, `.`, and `..` segments without silently broadening invalid paths.
  - Preserves trailing `/` when present so `"workspaces/1/"` does not match `"workspaces/10/"`.
- **Abstract methods**:
  - `iter_objects(prefix: str = "", *, page_size: int = 100) -> Iterator[StoredObjectSummary]`
  - `get_metadata(storage_key: str) -> StoredObjectSummary`
  - `copy_object(source_key: str, dest_key: str, *, overwrite: bool = False) -> StoredObjectSummary`

---

## 3. Local Backend Implementation (`backend/app/storage/local.py`)

- **`iter_objects()`**: Validates `page_size >= 1` and `prefix`, resolves the deepest safe directory inside `self.root_dir`, verifies `is_relative_to(self.root_dir)`, and streams files via `os.walk(..., followlinks=False)` with per-directory deterministic sorting and symlink skipping. Translates `PermissionError` to `StoragePermissionError` and missing prefix directories to an empty iterator.
- **`get_metadata()`**: Resolves `_safe_path(clean_key)` and inspects `stat()` without reading file bytes, returning `StoredObjectSummary` with UTC `st_mtime` and translating `FileNotFoundError` / `PermissionError` to `StorageObjectNotFoundError` / `StoragePermissionError`.
- **`copy_object()`**: Validates both keys, rejects self-copy, verifies source metadata and non-existence of destination when `overwrite=False`, streams in 64 KB chunks to a sibling `NamedTemporaryFile` in `dst_path.parent`, verifies copied byte size, and publishes atomically:
  - When `overwrite=False`: uses `os.link(tmp_path, dst_path)` (POSIX atomic no-replace link, translating `FileExistsError` into `StorageConflictError` and `OSError` into `StoragePermissionError`/`StorageError` without falling back to `os.replace()`), then unlinks `tmp_path` in `finally`.
  - When `overwrite=True`: uses `os.replace(tmp_path, dst_path)`.
  - Cleans up `tmp_path` on all exit paths while leaving `src_path` untouched.

---

## 4. S3 Backend Implementation (`backend/app/storage/s3.py`)

- **`iter_objects()`**: Paginates lazily via `list_objects_v2(..., Prefix=full_prefix, MaxKeys=page_size, ContinuationToken=...)`, strips `self.prefix`, skips directory marker keys (`""` or trailing `"/"`), normalizes `LastModified` to UTC (`None` if omitted), and translates `ClientError` / `BotoCoreError` via `_translate_error()`.
- **`get_metadata()`**: Calls `head_object`, extracts `ContentLength` and UTC-normalized `LastModified` (`None` if omitted), and translates errors consistently.
- **`copy_object()`**: Validates both keys, verifies source existence/size via `get_metadata()`, fails fast on objects exceeding the 5 GiB (`5 * 1024**3` bytes) single-request S3 `CopyObject` limit without modifying source or destination, enforces `overwrite=False` via pre-copy `exists()`, performs server-side `copy_object` with `ServerSideEncryption="AES256"`, verifies destination existence and size via `get_metadata()`, and deletes a mismatched destination when `overwrite=False` before raising `StorageError`. Source is never deleted.

---

## 5. Configuration Decisions (`backend/app/config.py`)

- Added `StorageSettings` (`storage_backend`, `local_storage_dir`, `s3_bucket_name`, `s3_region`, `s3_endpoint_url`, `s3_key_prefix`) with `StorageSettings.from_env()`.
- `BackendSettings.from_env()` now delegates storage env parsing to `StorageSettings.from_env()`, eliminating duplication while keeping strict `JWT_SECRET_KEY` enforcement intact for `BackendSettings`.
- No new environment variables were introduced; future cleanup CLI commands can combine `StorageSettings.from_env()` with `config.settings.Settings.from_env()` without requiring `JWT_SECRET_KEY`.

---

## 6. Security Controls

- Strict prefix validation rejects traversal (`..`, `.`), null bytes, backslashes, `//`, and leading `/`.
- Trailing-slash prefix isolation prevents `workspaces/1/` from matching `workspaces/10/`.
- Local backend refuses symlinks and checks `is_relative_to(self.root_dir)` on both prefix root and walked entries.
- `copy_object` refuses self-copy and refuses destination overwrite by default (`StorageConflictError`).
- `StorageSettings` contains no secrets and does not weaken API JWT validation.

---

## 7. Test Coverage & Exact Results

- **Focused lifecycle & STR-01 tests** (`.venv/bin/pytest tests/test_storage_lifecycle.py tests/test_s3_storage_and_worker.py -v`):
  - **46 passed** in 0.94s (`38` tests in `tests/test_storage_lifecycle.py`, `8` tests in `tests/test_s3_storage_and_worker.py`).
- **Repeated concurrency verification** (`for i in {1..10}; do .venv/bin/pytest tests/test_storage_lifecycle.py -k test_local_copy_overwrite_false_concurrent_race -q || exit 1; done`):
  - **10/10 iterations passed**.
- **Full Python test suite** (`.venv/bin/pytest -q`):
  - **166 passed, 1 warning** (`StarletteDeprecationWarning` on `httpx` in FastAPI `TestClient`) in 10.45s.
- All S3 tests used an in-memory `_LifecycleFakeS3Client` or `unittest.mock.MagicMock`; zero live AWS calls were made.

---

## 8. Performance Considerations

- `S3StorageBackend.iter_objects()` fetches one page (`MaxKeys=page_size`) per generator yield cycle, keeping memory usage `O(page_size)`.
- `LocalStorageBackend.iter_objects()` streams directories via `os.walk` and prunes non-matching top-level prefixes when possible.
- `LocalStorageBackend.copy_object()` streams in 64 KB chunks; `S3StorageBackend.copy_object()` uses server-side S3 copy without downloading bytes.

---

## 9. Known Limitations

- **Local `overwrite=False` filesystem requirement:** Atomic no-overwrite publication relies on `os.link()` on the same filesystem as `dst_path`; filesystems without hard-link support fail closed with `StorageError` rather than falling back to `os.replace()`.
- **S3 `overwrite=False` atomicity:** Enforced via pre-copy `head_object` (`exists()`) before `copy_object` (best-effort against concurrent external writers; Phase 2 cleanup will enforce cooperative coordination via PostgreSQL `pg_try_advisory_lock`).
- **S3 5 GiB single-request `CopyObject` limit:** Objects > 5 GiB fail fast without modifying source or destination; multipart copy is not required for PipeCraft's CSV dataset sizes (`MAX_UPLOAD_SIZE_MB`).
- **Local `page_size`:** Accepted for interface parity; `os.walk` streams per directory rather than batching into fixed-size pages.
- **Live AWS validation:** Remains pending AWS infrastructure provisioning (`STR01-03`).

---

## 10. Phase 2 Prerequisites

Phase 2 (Orphan Detection, Retention Evaluation & Quarantine/Recovery Engine) can now build directly on:
- `StorageBackend.iter_objects()`, `get_metadata()`, `copy_object()`, and `StorageConflictError`.
- `StorageSettings.from_env()` + `config.settings.Settings.from_env()`.
