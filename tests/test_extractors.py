"""Unit tests for API and CSV extractors (no live network or DB calls)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import requests

from config.settings import Settings, get_settings
from src.extract.api_extractor import APIExtractionError, extract_products
from src.extract.csv_extractor import (
    CSVExtractionError,
    extract_customers_csv,
    extract_orders_csv,
)


class _FakeResponse:
    """Minimal mock of requests.Response for unit testing."""

    def __init__(
        self,
        payload: Any = None,
        status_code: int = 200,
        json_error: bool = False,
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self._json_error = json_error

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        if self._json_error:
            raise ValueError("Invalid JSON")
        return self._payload


class _FakeSession:
    """Minimal mock of requests.Session that records calls and returns queued responses."""

    def __init__(self, responses: list[_FakeResponse] | Exception) -> None:
        self._responses = responses
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, params: dict[str, Any], timeout: int) -> _FakeResponse:
        self.calls.append({"url": url, "params": dict(params), "timeout": timeout})
        if isinstance(self._responses, Exception):
            raise self._responses
        return self._responses.pop(0)

    def close(self) -> None:
        return None


def _test_settings(tmp_path: Path, page_limit: int = 2) -> Settings:
    base = get_settings()
    return replace(
        base,
        api_page_limit=page_limit,
        api_timeout_seconds=5,
        raw_data_dir=tmp_path / "raw",
        rejected_data_dir=tmp_path / "rejected",
        sample_data_dir=tmp_path / "sample",
    )


def test_api_extractor_paginates_and_preserves_raw_snapshot(tmp_path: Path) -> None:
    cfg = _test_settings(tmp_path, page_limit=2)
    pages = [
        _FakeResponse(
            {"products": [{"id": 1, "title": "A"}, {"id": 2, "title": "B"}], "total": 5, "skip": 0, "limit": 2}
        ),
        _FakeResponse(
            {"products": [{"id": 3, "title": "C"}, {"id": 4, "title": "D"}], "total": 5, "skip": 2, "limit": 2}
        ),
        _FakeResponse(
            {"products": [{"id": 5, "title": "E"}], "total": 5, "skip": 4, "limit": 2}
        ),
    ]
    session = _FakeSession(pages)

    result = extract_products(settings=cfg, session=session)  # type: ignore[arg-type]

    assert result.total_reported == 5
    assert [item["id"] for item in result.records] == [1, 2, 3, 4, 5]
    assert [call["params"]["skip"] for call in session.calls] == [0, 2, 4]
    assert all(call["timeout"] == 5 for call in session.calls)

    assert result.snapshot_path.exists()
    assert result.snapshot_path.parent == tmp_path / "raw"
    snapshot_data = json.loads(result.snapshot_path.read_text(encoding="utf-8"))
    assert snapshot_data["page_count"] == 3
    assert len(snapshot_data["pages"]) == 3
    assert snapshot_data["pages"][0]["products"][0]["title"] == "A"


def test_api_extractor_handles_http_error(tmp_path: Path) -> None:
    cfg = _test_settings(tmp_path)
    session = _FakeSession([_FakeResponse(status_code=500)])

    with pytest.raises(APIExtractionError, match="HTTP request failed"):
        extract_products(settings=cfg, session=session)  # type: ignore[arg-type]


def test_api_extractor_handles_timeout(tmp_path: Path) -> None:
    cfg = _test_settings(tmp_path)
    session = _FakeSession(requests.Timeout("Request timed out"))

    with pytest.raises(APIExtractionError, match="HTTP request failed"):
        extract_products(settings=cfg, session=session)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_response",
    [
        _FakeResponse(json_error=True),
        _FakeResponse(payload=["not", "a", "dict"]),
        _FakeResponse(payload={"products": "not-a-list", "total": 1}),
        _FakeResponse(payload={"products": [], "total": -1}),
    ],
)
def test_api_extractor_handles_malformed_responses(
    tmp_path: Path,
    bad_response: _FakeResponse,
) -> None:
    cfg = _test_settings(tmp_path)
    session = _FakeSession([bad_response])

    with pytest.raises(APIExtractionError):
        extract_products(settings=cfg, session=session)  # type: ignore[arg-type]


def test_csv_extractor_customers_and_snapshot(tmp_path: Path) -> None:
    cfg = _test_settings(tmp_path)
    csv_path = tmp_path / "customers.csv"
    df_in = pd.DataFrame(
        [
            {
                "customer_id": "CUST-0001",
                "full_name": "Aarav Sharma",
                "email": "aarav@example.com",
                "city": "Bengaluru",
                "country": "India",
                "segment": "Retail",
                "signup_date": "2024-05-01",
            }
        ]
    )
    df_in.to_csv(csv_path, index=False)

    result = extract_customers_csv(source_path=csv_path, settings=cfg)

    assert result.row_count == 1
    assert result.dataframe.iloc[0]["customer_id"] == "CUST-0001"
    assert result.snapshot_path.exists()
    assert result.snapshot_path.parent == tmp_path / "raw"
    assert result.snapshot_path.read_text(encoding="utf-8") == csv_path.read_text(encoding="utf-8")


def test_csv_extractor_orders_and_snapshot(tmp_path: Path) -> None:
    cfg = _test_settings(tmp_path)
    csv_path = tmp_path / "orders.csv"
    df_in = pd.DataFrame(
        [
            {
                "order_id": "ORD-1001",
                "order_item_id": 1,
                "customer_id": "CUST-0001",
                "product_id": 1,
                "order_date": "2026-01-08",
                "quantity": 2,
                "unit_price": 9.99,
                "discount_amount": 0.0,
                "order_status": "completed",
                "updated_at": "2026-01-08T10:30:00+00:00",
            }
        ]
    )
    df_in.to_csv(csv_path, index=False)

    result = extract_orders_csv(source_path=csv_path, settings=cfg)

    assert result.row_count == 1
    assert result.dataframe.iloc[0]["order_id"] == "ORD-1001"
    assert result.snapshot_path.exists()


def test_csv_extractor_raises_on_missing_columns(tmp_path: Path) -> None:
    cfg = _test_settings(tmp_path)
    csv_path = tmp_path / "bad_customers.csv"
    pd.DataFrame([{"customer_id": "CUST-0001", "full_name": "Only Two Cols"}]).to_csv(
        csv_path, index=False
    )

    with pytest.raises(CSVExtractionError, match="missing required columns"):
        extract_customers_csv(source_path=csv_path, settings=cfg)

    assert not (tmp_path / "raw").exists()


def test_csv_extractor_raises_on_missing_file(tmp_path: Path) -> None:
    cfg = _test_settings(tmp_path)
    with pytest.raises(CSVExtractionError, match="not found"):
        extract_orders_csv(source_path=tmp_path / "does_not_exist.csv", settings=cfg)
