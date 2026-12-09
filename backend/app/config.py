"""Environment-based settings for the PipeCraft 2.0 FastAPI backend."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from config.settings import PROJECT_ROOT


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

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "BackendSettings":
        dotenv_path = env_file or (PROJECT_ROOT / ".env")
        load_dotenv(dotenv_path=dotenv_path, override=False)

        secret = os.getenv("JWT_SECRET_KEY", "").strip()
        if not secret or secret == "change-me-to-a-long-random-secret-in-production":
            # Ephemeral per-process dev secret when no production secret is configured
            secret = secrets.token_urlsafe(32)

        raw_origins = os.getenv(
            "API_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        )
        cors_origins = tuple(
            origin.strip() for origin in raw_origins.split(",") if origin.strip()
        )
        max_mb = int(os.getenv("MAX_UPLOAD_SIZE_MB", "10"))

        persistence = os.getenv("PLATFORM_PERSISTENCE", "memory").lower()
        if persistence not in {"memory", "postgres"}:
            raise ValueError(
                f"Invalid PLATFORM_PERSISTENCE='{persistence}'. Expected 'memory' or 'postgres'."
            )

        return cls(
            jwt_secret_key=secret,
            jwt_algorithm=os.getenv("JWT_ALGORITHM", "HS256"),
            jwt_expire_minutes=int(os.getenv("JWT_EXPIRE_MINUTES", "60")),
            cors_origins=cors_origins,
            storage_backend=os.getenv("STORAGE_BACKEND", "local").lower(),
            local_storage_dir=PROJECT_ROOT
            / os.getenv("LOCAL_STORAGE_DIR", "data/uploads"),
            max_upload_size_bytes=max_mb * 1024 * 1024,
            platform_persistence=persistence,
        )


_cached_settings: BackendSettings | None = None


def get_backend_settings() -> BackendSettings:
    """Return cached BackendSettings so ephemeral dev JWT secrets stay consistent per process."""
    global _cached_settings
    if _cached_settings is None:
        _cached_settings = BackendSettings.from_env()
    return _cached_settings
