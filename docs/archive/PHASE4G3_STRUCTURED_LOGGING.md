# PipeCraft 2.0 — Phase 4G-3: Structured Logging & Request ID Correlation (`OBS-02`)

**Baseline:** `d7d2003` (`feat(observability): add database readiness health checks`)
**Scope:** `OBS-02` only (request ID correlation, structured JSON logging, redaction, CLI compatibility; not yet committed).

---

## 1. Request ID Lifecycle

- Implemented in `backend/app/middleware/request_id.py` (`RequestIDMiddleware`).
- Every incoming HTTP request is assigned a correlation ID stored in a request-scoped `contextvars.ContextVar` (`_request_id_ctx`) and `request.state.request_id`.
- On completion (normal response, `4xx`, `429`, or unhandled `500`), `_request_id_ctx.reset(token)` is guaranteed in `finally`, preventing any cross-request leakage under async concurrency.

## 2. Incoming ID Validation Rules

- `is_valid_request_id()` accepts incoming `X-Request-ID` values matching `^[A-Za-z0-9._-]{8,64}$` (bounded 8–64 characters; no spaces, control characters, `\r`, or `\n`).
- Missing, empty, malformed, overlong, or newline-containing IDs are rejected and replaced with a cryptographically random `uuid4().hex` (32 hex chars).

## 3. Response Header Behavior

- `RequestIDMiddleware` sets `X-Request-ID` (configurable via `REQUEST_ID_HEADER`) on all responses, including `4xx` and `429` rate-limit responses.
- `safe_unhandled_exception_handler` in `backend/app/main.py` attaches `X-Request-ID` from `request.state.request_id` on `500` responses.
- `CORSMiddleware` includes `REQUEST_ID_HEADER` in `allow_headers` and `expose_headers`.

## 4. JSON Log Schema

Configured in `backend/app/logging_config.py` (`JsonLogFormatter`) under the `backend.app` logger hierarchy (`propagate = False`):

- `timestamp`: UTC ISO-8601 timestamp
- `level`: `DEBUG` | `INFO` | `WARNING` | `ERROR` | `CRITICAL`
- `logger`: logger name
- `message`: sanitized log message
- `request_id`: active request ID or `null` outside request context
- `module`, `function`, `line`, `service` (`"pipecraft-api"`)
- Optional HTTP fields: `method`, `path`, `status_code`, `duration_ms`
- Optional `exception`: `{"type", "message", "traceback"}` (sanitized)

Example JSON log record (fake, non-sensitive values):

```json
{"timestamp": "2026-12-10T09:50:00.123456+00:00", "level": "INFO", "logger": "backend.app.middleware.request_id", "message": "HTTP request completed", "request_id": "req-example-01", "module": "request_id", "function": "_log_response", "line": 126, "service": "pipecraft-api", "method": "GET", "path": "/api/v1/projects", "status_code": 200, "duration_ms": 4.12}
```

Serialization failures fall back to a minimal valid JSON record (`[LOG_SERIALIZATION_ERROR]`) without crashing the request.

## 5. Redaction Rules

- **Dictionary keys (`sanitize_value`):** Non-destructively replaces values for sensitive keys case-insensitively (`password`, `password_confirm`, `authorization`, `bearer`, `jwt`, `token`, `access_token`, `refresh_token`, `upload_token`, `api_key`, `secret`, `secret_key`, `jwt_secret_key`, `db_password`, `database_url`, `connection_string`, `dsn`, `cookie`, `set-cookie`, `session`, `private_key`, `client_secret`, `aws_secret_access_key`) across nested dicts and lists with `[REDACTED]`.
- **String patterns (`sanitize_string`):** Redacts URL-embedded credentials (`scheme://user:[REDACTED]@host`), `Bearer [REDACTED]`, raw JWTs (`eyJ...`), `key=value` secrets, and escapes `\r` / `\n` to `\\r` / `\\n` to prevent newline log injection.

## 6. Exception Logging Behavior

- Unhandled route exceptions are logged once at `ERROR` in `RequestIDMiddleware` with `request_id`, `method`, `path`, `status_code=500`, `duration_ms`, and sanitized `exception` (`type`, sanitized `message` capped at 500 chars, sanitized traceback capped at 2000 chars).
- Clients receive only `{"detail": "An unexpected internal error occurred."}` with `X-Request-ID`.

## 7. HTTP Request & Health-Probe Logging Policy

- `2xx`/`3xx`: `INFO` (`HTTP request completed`).
- `4xx` (including `429`): `WARNING` (`HTTP request rejected`).
- `5xx`: `ERROR` (`HTTP request failed` / `HTTP request failed with unhandled exception`).
- Query strings, request/response bodies, and arbitrary headers are never logged.
- **Health probes (`/api/v1/health`, `/health/live`, `/health/ready`):** Suppressed from `INFO` (logged at `DEBUG` only) when `HEALTH_PROBE_LOG_ENABLED=false` (default) and `status_code < 400`.

## 8. Configuration Options & Defaults

| Env Var | Default | Valid Values |
|---|---|---|
| `LOG_FORMAT` | `json` | `json`, `text` |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `REQUEST_ID_HEADER` | `X-Request-ID` | Non-empty header name without whitespace |
| `REQUEST_LOGGING_ENABLED` | `true` | `true`, `false` |
| `HEALTH_PROBE_LOG_ENABLED` | `false` | `true`, `false` |

## 9. CLI Logging Compatibility

- `src/utils/logger.py` (`get_logger`) is unchanged and remains independent from `backend.app` logging.
- `python -m src.main run` continues to emit human-readable plain-text logs (`YYYY-MM-DD HH:MM:SS | LEVEL | module | message`) even when backend JSON logging is active.

## 10. Local Testing & Verification

```bash
.venv/bin/pytest tests/test_request_id.py tests/test_structured_logging.py -v
.venv/bin/pytest -q
```

- **Focused tests:** `9 passed, 1 warning in 0.91s`.
- **Full Python suite:** `112 passed, 1 warning in 9.07s`.

## 11. Known Limitations

- Worker (`backend/worker/runner.py`) still uses `src/utils/logger.py` plain-text logging and does not yet persist `X-Request-ID` into `platform.etl_jobs` (zero-migration scope; worker supervision & logging alignment belongs to Phase 4G-4).
- Uvicorn's own server access logger (`uvicorn.access`) is controlled by Uvicorn CLI flags (`--no-access-log` recommended in production `systemd` so `RequestIDMiddleware` is the sole structured HTTP access log).
