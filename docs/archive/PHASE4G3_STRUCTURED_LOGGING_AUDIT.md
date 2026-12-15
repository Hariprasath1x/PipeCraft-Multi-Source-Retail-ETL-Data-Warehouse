# PipeCraft 2.0 — Phase 4G-3 Independent Security & Observability Audit Report

**Phase:** 4G-3 — `OBS-02` Structured Logging & Request ID Correlation
**Audit Date:** 2026-12-10
**Repository:** `/Users/hariprasathc/Projects/pipecraft`
**Branch / Baseline:** `main` at `d7d2003` (`feat(observability): add database readiness health checks`)
**Audit Type:** Read-Only Independent Security & Observability Audit
**Final Decision:** **APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

---

## 1. Executive Summary

Phase 4G-3 implements validated `X-Request-ID` correlation (`ContextVar`-backed), single-line UTC JSON logging, centralized non-destructive redaction, HTTP lifecycle logging with low-noise health-probe suppression, and full preservation of CLI human-readable text logging.

- **Zero P0 or P1 defects** were identified.
- **Two P2 (Medium)** and **two P3 (Low)** non-blocking findings were identified around quoted secret strings in `_KV_SECRET_RE`, standard `LogRecord` `extra` attribute handling, Starlette `ServerErrorMiddleware` CORS behavior on `500`s, and minor test coverage gaps.
- All `9` focused tests (`tests/test_request_id.py`, `tests/test_structured_logging.py`) and all `112` tests in the full Python suite pass cleanly.

---

## 2. Audit Scope and Methodology

Inspected files:
- **Implementation:** `backend/app/config.py`, `backend/app/main.py`, `backend/app/logging_config.py`, `backend/app/middleware/request_id.py`, `backend/app/middleware/rate_limit.py`
- **Tests:** `tests/test_request_id.py`, `tests/test_structured_logging.py`, `tests/test_rate_limiting.py`, `tests/test_health_readiness.py`, `tests/test_backend_api.py`
- **CLI Logging:** `src/utils/logger.py`, `src/main.py`
- **Documentation:** `docs/PHASE4G_OPERATIONAL_HARDENING_PLAN.md`, `docs/PHASE4G3_STRUCTURED_LOGGING.md`

Executed verification commands (all post-final-edit, zero timeouts):
- `.venv/bin/pytest tests/test_request_id.py tests/test_structured_logging.py -v`
- `.venv/bin/pytest -q`
- `git diff src/utils/logger.py`
- `git diff --check`
- `git status --short`

---

## 3. Request ID Implementation Review

- `is_valid_request_id()` (`backend/app/middleware/request_id.py:41-45`) enforces `^[A-Za-z0-9._-]{8,64}$`, rejecting empty, `<8` char, `>64` char, whitespace, control characters, and `\r`/`\n` log-injection payloads.
- `resolve_request_id()` (`:48-53`) generates `uuid4().hex` when missing or invalid.
- `RequestIDMiddleware.dispatch()` (`:64-93`) sets `request.state.request_id` and `_request_id_ctx`, attaches `X-Request-ID` to all normal/4xx/429 responses, and `safe_unhandled_exception_handler` (`backend/app/main.py:76-84`) attaches `X-Request-ID` from `request.state.request_id` on `500` responses.

---

## 4. Context Isolation and Concurrency Review

- `_request_id_ctx` (`backend/app/middleware/request_id.py:29-31`) is a `contextvars.ContextVar` initialized to `None`.
- `token = _request_id_ctx.set(request_id)` (`:66`) is unconditionally paired with `_request_id_ctx.reset(token)` in `finally:` (`:92-93`).
- `test_concurrent_requests_do_not_leak_request_ids` (`tests/test_request_id.py:143-170`) verifies overlapping async requests preserve isolated `request_id` values and reset to `None` afterward.

---

## 5. Middleware Ordering and Response Propagation

Verified ASGI execution order in `backend/app/main.py:53-74`:
- **Inbound:** `ServerErrorMiddleware -> CORSMiddleware -> RequestIDMiddleware -> RateLimitMiddleware -> ExceptionMiddleware -> Router`.
- **Outbound (2xx / 4xx / 429):** `Router / RateLimitMiddleware -> RequestIDMiddleware (attaches X-Request-ID + logs once) -> CORSMiddleware (attaches CORS + Access-Control-Expose-Headers: X-Request-ID)`.
- **Unhandled 500:** `RequestIDMiddleware` logs once at `ERROR` with `request_id` and sanitized `exception`, resets `_request_id_ctx`, and `ServerErrorMiddleware` invokes `safe_unhandled_exception_handler` which attaches `X-Request-ID`. *(See Finding `4G3-03` regarding CORS headers on `500`.)*

---

## 6. Structured Logging Architecture

- `configure_backend_logging()` (`backend/app/logging_config.py:185-220`) configures only the `backend.app` logger (`propagate = False`) and tags its handler (`_pipecraft_backend_handler`) for idempotent updates without duplicate handlers or records.
- `JsonLogFormatter.format()` (`:123-166`) emits single-line UTC ISO-8601 JSON with `timestamp`, `level`, `logger`, `message`, `request_id`, `module`, `function`, `line`, `service`, optional HTTP fields, and sanitized `exception`, plus a safe fallback on serialization failure.

---

## 7. Sensitive Data Redaction and Security

- `sanitize_value()` (`backend/app/logging_config.py:81-98`) non-destructively redacts nested `dict`, `list`, and `tuple` values using case-insensitive `_is_sensitive_key()` (`:61-68`) and depth cap (`_depth > 10`).
- `sanitize_string()` (`:71-78`) redacts URL credentials (`_URL_CREDS_RE`), `Bearer` tokens (`_BEARER_RE`), raw JWTs (`_JWT_RE`), `key=value` secrets (`_KV_SECRET_RE`), and escapes `\r`/`\n` to `\\r`/`\\n`.
- `_sanitize_exception()` (`:101-111`) sanitizes both exception messages and traceback frames.
- **Confirmed Regex Limitation (`4G3-02`):** `_KV_SECRET_RE` does not redact quoted values containing spaces or JSON-escaped `key: "value"` pairs inside free-form strings.

---

## 8. HTTP Request Logging Review

- `RequestIDMiddleware._log_response()` (`backend/app/middleware/request_id.py:95-126`) logs `2xx`/`3xx` at `INFO`, `4xx`/`429` at `WARNING`, and `5xx` at `ERROR`, using `request.url.path` (never query strings or request/response bodies).
- Health probes (`/api/v1/health`, `/health/live`, `/health/ready`) with `status_code < 400` log at `DEBUG` only when `HEALTH_PROBE_LOG_ENABLED=false` (default).
- No duplicate `500` logs occur because `safe_unhandled_exception_handler` delegates logging to `RequestIDMiddleware`.

---

## 9. Configuration Validation

`BackendSettings` (`backend/app/config.py`) validates `log_format` (`json` | `text`), `log_level` (`DEBUG`..`CRITICAL`), `request_id_header` (non-empty, no whitespace), `request_logging_enabled`, and `health_probe_log_enabled` in `__post_init__`. Defaults are safe and `.env` was not modified.

---

## 10. CLI Compatibility

`git diff src/utils/logger.py` is empty. `src/utils/logger.py` configures `src.*` loggers with `propagate = False` and plain-text `DEFAULT_LOG_FORMAT`. `test_cli_logging_remains_human_readable_text` confirms CLI logs remain plain text even after `configure_backend_logging()` sets `LOG_FORMAT=json`.

---

## 11. Test Coverage and Execution Results

- `.venv/bin/pytest tests/test_request_id.py tests/test_structured_logging.py -v`: **9 passed, 1 warning in 0.88s**.
- `.venv/bin/pytest -q`: **112 passed, 1 warning in 8.90s** (includes `test_rate_limiting.py`, `test_health_readiness.py`, `test_backend_api.py`, `test_p0_security_hardening.py`, etc.).
- `git diff --check`: Exited `0`.

Tests genuinely exercise real `RequestIDMiddleware`, async concurrency, `429`/`500` propagation, JSON output, redaction, and CLI isolation. Minor coverage gaps exist for `SanitizedTextFormatter` (`LOG_FORMAT=text`), `REQUEST_LOGGING_ENABLED=false`, and `HEALTH_PROBE_LOG_ENABLED=true` (`4G3-04`).

---

## 12. Findings Register (P0–P3)

### `4G3-01` — `JsonLogFormatter` Reads `record.extra` Instead of Standard `LogRecord` Extra Attributes
- **Severity:** **P2 (Medium)**
- **Location:** `backend/app/logging_config.py:145-147`
- **Actual Behavior:** Checks `getattr(record, "extra", None)`, whereas Python `logger.info("msg", extra={"job_id": 1})` attaches `"job_id"` directly on `record`, not `record.extra`.
- **Why It Matters:** Callers passing `extra={"job_id": 1}` will not see `job_id` in JSON output (though this also prevents accidental unredacted `extra` keys from leaking).
- **Recommended Correction:** Either document the `extra={"extra": {...}}` convention or inspect non-standard `LogRecord` attributes and pass them through `sanitize_value()`.
- **Blocks Approval?** **No**.

### `4G3-02` — `_KV_SECRET_RE` Does Not Redact Quoted or JSON-Stringified Secrets in Free-Form Text
- **Severity:** **P2 (Medium)**
- **Location:** `backend/app/logging_config.py:56-58`
- **Actual Behavior:** `_KV_SECRET_RE` matches `([^\s,;'\"]+)`, so `password='my pass'` or `{"password": "my secret"}` inside an exception string stops at the opening quote and does not redact the secret.
- **Why It Matters:** If a third-party exception stringifies a JSON payload or quoted password, `sanitize_string()` would miss it (dictionary logs via `sanitize_value()` are unaffected).
- **Recommended Correction:** Extend `_KV_SECRET_RE` (or add a quoted-value pattern) to match `'[^']*'` and `"[^"]*"` after `=` or `:`.
- **Blocks Approval?** **No**.

### `4G3-03` — Unhandled `500` Responses Bypass `CORSMiddleware`
- **Severity:** **P3 (Low)**
- **Location:** `backend/app/main.py:61-84`
- **Actual Behavior:** Starlette's `ServerErrorMiddleware` wraps `CORSMiddleware`, so `safe_unhandled_exception_handler` returns `X-Request-ID` and sanitized `500` JSON without CORS headers.
- **Why It Matters:** Browser SPAs on cross-origin setups see a CORS error masking the `500` status on unexpected crashes (normal `4xx`/`429` responses still have CORS headers).
- **Recommended Correction:** Keep as-is (standard FastAPI/Starlette behavior) or handle `Exception` inside an inner middleware if cross-origin `500` CORS headers are needed.
- **Blocks Approval?** **No**.

### `4G3-04` — Untested `LOG_FORMAT=text`, `REQUEST_LOGGING_ENABLED=false`, and `HEALTH_PROBE_LOG_ENABLED=true`
- **Severity:** **P3 (Low)**
- **Location:** `tests/test_structured_logging.py`
- **Actual Behavior:** All 5 logging tests use `LOG_FORMAT=json`, `REQUEST_LOGGING_ENABLED=true`, and `HEALTH_PROBE_LOG_ENABLED=false`.
- **Recommended Correction:** Add assertions for `SanitizedTextFormatter`, `REQUEST_LOGGING_ENABLED=false`, and `HEALTH_PROBE_LOG_ENABLED=true`.
- **Blocks Approval?** **No**.

---

## 13. Required Corrections

None required prior to Phase 4G-3 commit. All P0/P1 security, correlation, redaction, and CLI-compatibility requirements are met.

---

## 14. Non-Blocking Recommendations

1. Extend `_KV_SECRET_RE` in `backend/app/logging_config.py` to cover quoted/JSON-stringified secrets (`4G3-02`).
2. Standardize/support `LogRecord` custom `extra` attributes cleanly (`4G3-01`).
3. Add test coverage for `LOG_FORMAT=text`, `REQUEST_LOGGING_ENABLED=false`, and `HEALTH_PROBE_LOG_ENABLED=true` (`4G3-04`).

---

## 15. Final Approval Decision

**Decision: APPROVED WITH NON-BLOCKING RECOMMENDATIONS**

Phase 4G-3 delivers validated `X-Request-ID` correlation, `ContextVar` concurrency safety, `429`/`500` header propagation, single-line UTC JSON logging, non-destructive nested redaction, low-noise health-probe logging, and untouched CLI text logging, with all `112` Python tests passing.
