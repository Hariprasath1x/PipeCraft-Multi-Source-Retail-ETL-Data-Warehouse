"""Structured console and file logging utilities for PipeCraft."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from config.settings import PROJECT_ROOT, get_settings

DEFAULT_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def get_logger(
    name: str,
    level: str | None = None,
    log_dir: Path | None = None,
    log_filename: str = "pipecraft.log",
) -> logging.Logger:
    """Return a configured logger writing to both stdout and a log file.

    Avoids attaching duplicate handlers if called multiple times with the
    same logger name.
    """
    logger = logging.getLogger(name)
    resolved_level = (level or get_settings().log_level).upper()
    numeric_level = getattr(logging, resolved_level, logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        fmt=DEFAULT_LOG_FORMAT,
        datefmt=DEFAULT_DATE_FORMAT,
    )

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(numeric_level)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    target_dir = log_dir or (PROJECT_ROOT / "logs")
    target_dir.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(target_dir / log_filename, encoding="utf-8")
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger


def log_exception(
    logger: logging.Logger,
    message: str,
    exc: BaseException,
) -> None:
    """Log an error message along with full exception traceback details."""
    logger.error("%s: %s", message, exc, exc_info=exc)
