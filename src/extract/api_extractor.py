"""DummyJSON Products REST API extractor with pagination and raw JSON preservation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from config.settings import Settings, get_settings
from src.utils.logger import get_logger, log_exception

logger = get_logger(__name__)


class APIExtractionError(RuntimeError):
    """Raised when extracting products from the REST API fails."""


@dataclass(frozen=True)
class APIExtractionResult:
    """Result container for a paginated product API extraction run."""

    records: list[dict[str, Any]]
    snapshot_path: Path
    total_reported: int


def _validate_page_payload(payload: Any) -> tuple[list[dict[str, Any]], int]:
    """Validate the structure of a single DummyJSON products page response."""
    if not isinstance(payload, dict):
        raise APIExtractionError("Malformed API response: expected a JSON object.")

    products = payload.get("products")
    total = payload.get("total")

    if not isinstance(products, list):
        raise APIExtractionError("Malformed API response: 'products' must be a list.")
    if not isinstance(total, int) or total < 0:
        raise APIExtractionError(
            "Malformed API response: 'total' must be a non-negative integer."
        )

    return products, total


def _save_raw_snapshot(
    raw_pages: list[dict[str, Any]],
    raw_dir: Path,
    extracted_at: datetime,
) -> Path:
    """Persist unmodified API response payloads as a timestamped JSON snapshot."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    timestamp = extracted_at.strftime("%Y%m%d_%H%M%S")
    snapshot_path = raw_dir / f"products_{timestamp}.json"

    snapshot_payload = {
        "extracted_at": extracted_at.isoformat(),
        "page_count": len(raw_pages),
        "pages": raw_pages,
    }
    snapshot_path.write_text(
        json.dumps(snapshot_payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return snapshot_path


def extract_products(
    settings: Settings | None = None,
    raw_dir: Path | None = None,
    session: requests.Session | None = None,
) -> APIExtractionResult:
    """Fetch all products from DummyJSON using limit/skip pagination.

    Preserves the raw API responses under data/raw/ without transforming records.
    """
    cfg = settings or get_settings()
    target_raw_dir = raw_dir or cfg.raw_data_dir
    endpoint = f"{cfg.dummyjson_base_url}/products"
    limit = cfg.api_page_limit
    timeout = cfg.api_timeout_seconds

    http = session or requests.Session()
    owns_session = session is None

    all_products: list[dict[str, Any]] = []
    raw_pages: list[dict[str, Any]] = []
    skip = 0
    total_reported = 0
    extracted_at = datetime.now(timezone.utc)

    try:
        while True:
            logger.info("Fetching products page: skip=%d, limit=%d", skip, limit)
            try:
                response = http.get(
                    endpoint,
                    params={"limit": limit, "skip": skip},
                    timeout=timeout,
                )
                response.raise_for_status()
            except requests.RequestException as exc:
                log_exception(logger, f"HTTP request failed for {endpoint}", exc)
                raise APIExtractionError(f"HTTP request failed: {exc}") from exc

            try:
                payload = response.json()
            except ValueError as exc:
                log_exception(logger, "Failed to decode JSON from API response", exc)
                raise APIExtractionError(f"Invalid JSON response: {exc}") from exc

            page_products, total_reported = _validate_page_payload(payload)
            raw_pages.append(payload)
            all_products.extend(page_products)

            if not page_products or len(all_products) >= total_reported:
                break

            skip += len(page_products)

        snapshot_path = _save_raw_snapshot(raw_pages, target_raw_dir, extracted_at)
        logger.info(
            "Extracted %d/%d products; raw snapshot saved to %s",
            len(all_products),
            total_reported,
            snapshot_path,
        )
        return APIExtractionResult(
            records=all_products,
            snapshot_path=snapshot_path,
            total_reported=total_reported,
        )
    finally:
        if owns_session:
            http.close()
