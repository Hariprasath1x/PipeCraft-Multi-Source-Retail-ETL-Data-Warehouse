"""Environment-based configuration for the PipeCraft ETL pipeline."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    """Immutable application settings loaded from environment variables."""

    db_host: str
    db_port: int
    db_name: str
    test_db_name: str
    db_user: str
    db_password: str | None
    dummyjson_base_url: str
    api_timeout_seconds: int
    api_page_limit: int
    raw_data_dir: Path
    rejected_data_dir: Path
    sample_data_dir: Path
    log_level: str
    db_connect_timeout_seconds: int = 5
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_recycle_seconds: int = 1800
    db_lock_timeout_ms: int = 5000
    db_statement_timeout_ms: int = 0

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "Settings":
        """Load settings from a .env file (if present) and process environment."""
        dotenv_path = env_file or (PROJECT_ROOT / ".env")
        load_dotenv(dotenv_path=dotenv_path, override=False)

        raw_password = os.getenv("DB_PASSWORD")
        db_password = raw_password if raw_password else None

        return cls(
            db_host=os.getenv("DB_HOST", "localhost"),
            db_port=int(os.getenv("DB_PORT", "5432")),
            db_name=os.getenv("DB_NAME", "pipecraft"),
            test_db_name=os.getenv("TEST_DB_NAME", "pipecraft_test"),
            db_user=os.getenv("DB_USER", "postgres"),
            db_password=db_password,
            dummyjson_base_url=os.getenv(
                "DUMMYJSON_BASE_URL", "https://dummyjson.com"
            ).rstrip("/"),
            api_timeout_seconds=int(os.getenv("API_TIMEOUT_SECONDS", "15")),
            api_page_limit=int(os.getenv("API_PAGE_LIMIT", "100")),
            raw_data_dir=PROJECT_ROOT / os.getenv("RAW_DATA_DIR", "data/raw"),
            rejected_data_dir=PROJECT_ROOT
            / os.getenv("REJECTED_DATA_DIR", "data/rejected"),
            sample_data_dir=PROJECT_ROOT / os.getenv("SAMPLE_DATA_DIR", "data/sample"),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            db_connect_timeout_seconds=int(os.getenv("DB_CONNECT_TIMEOUT_SECONDS", "5")),
            db_pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
            db_max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),
            db_pool_recycle_seconds=int(os.getenv("DB_POOL_RECYCLE_SECONDS", "1800")),
            db_lock_timeout_ms=int(os.getenv("DB_LOCK_TIMEOUT_MS", "5000")),
            db_statement_timeout_ms=int(os.getenv("DB_STATEMENT_TIMEOUT_MS", "0")),
        )

    def build_database_url(self, use_test_db: bool = False) -> URL:
        """Build a SQLAlchemy PostgreSQL URL using the psycopg v3 driver."""
        database = self.test_db_name if use_test_db else self.db_name
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=database,
        )


def get_settings() -> Settings:
    """Return a freshly loaded Settings instance."""
    return Settings.from_env()
