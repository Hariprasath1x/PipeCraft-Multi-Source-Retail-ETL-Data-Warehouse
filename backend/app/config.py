"""Environment-based settings for the PipeCraft 2.0 FastAPI backend."""

from __future__ import annotations

import ipaddress
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from config.settings import PROJECT_ROOT


MIN_JWT_SECRET_LENGTH = 32
DEFAULT_TRUSTED_PROXIES: tuple[str, ...] = ("127.0.0.1", "::1")
VALID_LOG_FORMATS: frozenset[str] = frozenset({"json", "text"})
VALID_LOG_LEVELS: frozenset[str] = frozenset(
    {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)
VALID_STORAGE_BACKENDS: frozenset[str] = frozenset({"local", "s3"})
KNOWN_PLACEHOLDER_SECRETS: frozenset[str] = frozenset(
    {
        "change-me-to-a-long-random-secret-in-production",
        "changeme",
        "secret",
        "dev-secret",
    }
)


def _parse_bool_env(raw_value: str, env_name: str) -> bool:
    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean value for {env_name}: '{raw_value}'.")


def _parse_positive_int_env(raw_value: str, env_name: str) -> int:
    try:
        parsed = int(raw_value.strip())
    except ValueError as exc:
        raise ValueError(f"{env_name} must be a positive integer.") from exc
    if parsed < 1:
        raise ValueError(f"{env_name} must be at least 1.")
    return parsed


@dataclass(frozen=True)
class StorageSettings:
    """Standalone storage backend settings usable without API JWT configuration."""

    storage_backend: str
    local_storage_dir: Path
    s3_bucket_name: str = ""
    s3_region: str = ""
    s3_endpoint_url: str | None = None
    s3_key_prefix: str = ""

    def __post_init__(self) -> None:
        if self.storage_backend not in VALID_STORAGE_BACKENDS:
            raise ValueError(
                f"Invalid STORAGE_BACKEND '{self.storage_backend}'. Expected 'local' or 's3'."
            )
        if self.storage_backend == "s3":
            if not self.s3_bucket_name.strip():
                raise ValueError("S3_BUCKET_NAME must be set when STORAGE_BACKEND=s3.")
            if not self.s3_region.strip():
                raise ValueError(
                    "S3_REGION (or AWS_REGION) must be set when STORAGE_BACKEND=s3."
                )

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "StorageSettings":
        dotenv_path = env_file or (PROJECT_ROOT / ".env")
        load_dotenv(dotenv_path=dotenv_path, override=False)
        return cls(
            storage_backend=os.getenv("STORAGE_BACKEND", "local").strip().lower(),
            local_storage_dir=PROJECT_ROOT
            / os.getenv("LOCAL_STORAGE_DIR", "data/uploads"),
            s3_bucket_name=os.getenv("S3_BUCKET_NAME", "").strip(),
            s3_region=(
                os.getenv("S3_REGION", "").strip()
                or os.getenv("AWS_REGION", "").strip()
            ),
            s3_endpoint_url=os.getenv("S3_ENDPOINT_URL", "").strip() or None,
            s3_key_prefix=os.getenv("S3_KEY_PREFIX", "").strip(),
        )


@dataclass(frozen=True)
class BackendSettings:
    """Immutable FastAPI backend configuration loaded from environment."""

    jwt_secret_key: str
    jwt_algorithm: str
    jwt_expire_minutes: int
    cors_origins: tuple[str, ...]
    storage_backend: str
    local_storage_dir: Path
    max_upload_size_bytes: int
    platform_persistence: str
    app_env: str = "development"
    rate_limit_enabled: bool = True
    trusted_proxies: tuple[str, ...] = DEFAULT_TRUSTED_PROXIES
    rate_limit_window_seconds: int = 60
    rate_limit_auth_requests: int = 10
    rate_limit_upload_requests: int = 20
    rate_limit_job_requests: int = 10
    rate_limit_read_requests: int = 120
    rate_limit_max_keys: int = 10000
    log_format: str = "json"
    log_level: str = "INFO"
    request_id_header: str = "X-Request-ID"
    request_logging_enabled: bool = True
    health_probe_log_enabled: bool = False
    s3_bucket_name: str = ""
    s3_region: str = ""
    s3_endpoint_url: str | None = None
    s3_key_prefix: str = ""

    def __post_init__(self) -> None:
        positive_fields = (
            ("rate_limit_window_seconds", self.rate_limit_window_seconds),
            ("rate_limit_auth_requests", self.rate_limit_auth_requests),
            ("rate_limit_upload_requests", self.rate_limit_upload_requests),
            ("rate_limit_job_requests", self.rate_limit_job_requests),
            ("rate_limit_read_requests", self.rate_limit_read_requests),
            ("rate_limit_max_keys", self.rate_limit_max_keys),
        )
        for field_name, value in positive_fields:
            if value < 1:
                raise ValueError(f"{field_name} must be at least 1.")

        for entry in self.trusted_proxies:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid TRUSTED_PROXIES entry '{entry}'. Must be a valid IP or CIDR."
                ) from exc

        if self.log_format not in VALID_LOG_FORMATS:
            raise ValueError(
                f"Invalid LOG_FORMAT '{self.log_format}'. Expected 'json' or 'text'."
            )
        if self.log_level not in VALID_LOG_LEVELS:
            raise ValueError(
                f"Invalid LOG_LEVEL '{self.log_level}'. Expected one of {sorted(VALID_LOG_LEVELS)}."
            )
        if not self.request_id_header or any(c.isspace() for c in self.request_id_header):
            raise ValueError("REQUEST_ID_HEADER must be a non-empty header name without spaces.")
        if self.storage_backend not in VALID_STORAGE_BACKENDS:
            raise ValueError(
                f"Invalid STORAGE_BACKEND '{self.storage_backend}'. Expected 'local' or 's3'."
            )
        if self.storage_backend == "s3":
            if not self.s3_bucket_name.strip():
                raise ValueError("S3_BUCKET_NAME must be set when STORAGE_BACKEND=s3.")
            if not self.s3_region.strip():
                raise ValueError("S3_REGION (or AWS_REGION) must be set when STORAGE_BACKEND=s3.")

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "BackendSettings":
        dotenv_path = env_file or (PROJECT_ROOT / ".env")
        load_dotenv(dotenv_path=dotenv_path, override=False)

        app_env = os.getenv("APP_ENV", "development").strip().lower()
        persistence = os.getenv("PLATFORM_PERSISTENCE", "memory").strip().lower()
        if persistence not in {"memory", "postgres"}:
            raise ValueError(
                f"Invalid PLATFORM_PERSISTENCE='{persistence}'. Expected 'memory' or 'postgres'."
            )

        secret = os.getenv("JWT_SECRET_KEY", "").strip()
        is_missing_or_placeholder = not secret or secret.lower() in KNOWN_PLACEHOLDER_SECRETS
        requires_strict_secret = persistence == "postgres" or app_env == "production"

        if requires_strict_secret:
            if is_missing_or_placeholder:
                raise ValueError(
                    "JWT_SECRET_KEY must be explicitly set to a non-placeholder secret "
                    "when PLATFORM_PERSISTENCE=postgres or APP_ENV=production."
                )
            if len(secret) < MIN_JWT_SECRET_LENGTH:
                raise ValueError(
                    f"JWT_SECRET_KEY must be at least {MIN_JWT_SECRET_LENGTH} characters long."
                )
        elif is_missing_or_placeholder:
            # Ephemeral per-process dev secret only for local memory-mode development
            secret = secrets.token_urlsafe(32)

        raw_origins = os.getenv(
            "API_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        )
        cors_origins = tuple(
            origin.strip() for origin in raw_origins.split(",") if origin.strip()
        )
        max_mb = int(os.getenv("MAX_UPLOAD_SIZE_MB", "10"))

        raw_trusted = os.getenv("TRUSTED_PROXIES", "127.0.0.1,::1")
        trusted_proxies = tuple(
            entry.strip() for entry in raw_trusted.split(",") if entry.strip()
        )
        storage = StorageSettings.from_env(env_file=dotenv_path)

        return cls(
            jwt_secret_key=secret,
            jwt_algorithm=os.getenv("JWT_ALGORITHM", "HS256"),
            jwt_expire_minutes=int(os.getenv("JWT_EXPIRE_MINUTES", "60")),
            cors_origins=cors_origins,
            storage_backend=storage.storage_backend,
            local_storage_dir=storage.local_storage_dir,
            max_upload_size_bytes=max_mb * 1024 * 1024,
            platform_persistence=persistence,
            app_env=app_env,
            rate_limit_enabled=_parse_bool_env(
                os.getenv("RATE_LIMIT_ENABLED", "true"), "RATE_LIMIT_ENABLED"
            ),
            trusted_proxies=trusted_proxies,
            rate_limit_window_seconds=_parse_positive_int_env(
                os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"),
                "RATE_LIMIT_WINDOW_SECONDS",
            ),
            rate_limit_auth_requests=_parse_positive_int_env(
                os.getenv("RATE_LIMIT_AUTH_REQUESTS", "10"),
                "RATE_LIMIT_AUTH_REQUESTS",
            ),
            rate_limit_upload_requests=_parse_positive_int_env(
                os.getenv("RATE_LIMIT_UPLOAD_REQUESTS", "20"),
                "RATE_LIMIT_UPLOAD_REQUESTS",
            ),
            rate_limit_job_requests=_parse_positive_int_env(
                os.getenv("RATE_LIMIT_JOB_REQUESTS", "10"),
                "RATE_LIMIT_JOB_REQUESTS",
            ),
            rate_limit_read_requests=_parse_positive_int_env(
                os.getenv("RATE_LIMIT_READ_REQUESTS", "120"),
                "RATE_LIMIT_READ_REQUESTS",
            ),
            rate_limit_max_keys=_parse_positive_int_env(
                os.getenv("RATE_LIMIT_MAX_KEYS", "10000"),
                "RATE_LIMIT_MAX_KEYS",
            ),
            log_format=os.getenv("LOG_FORMAT", "json").strip().lower(),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
            request_id_header=os.getenv("REQUEST_ID_HEADER", "X-Request-ID").strip(),
            request_logging_enabled=_parse_bool_env(
                os.getenv("REQUEST_LOGGING_ENABLED", "true"),
                "REQUEST_LOGGING_ENABLED",
            ),
            health_probe_log_enabled=_parse_bool_env(
                os.getenv("HEALTH_PROBE_LOG_ENABLED", "false"),
                "HEALTH_PROBE_LOG_ENABLED",
            ),
            s3_bucket_name=storage.s3_bucket_name,
            s3_region=storage.s3_region,
            s3_endpoint_url=storage.s3_endpoint_url,
            s3_key_prefix=storage.s3_key_prefix,
        )


_cached_settings: BackendSettings | None = None


def get_backend_settings() -> BackendSettings:
    """Return cached BackendSettings so ephemeral dev JWT secrets stay consistent per process."""
    global _cached_settings
    if _cached_settings is None:
        _cached_settings = BackendSettings.from_env()
    return _cached_settings
