"""Integration and unit tests for staging, warehouse, metadata, pipeline, and CLI."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import text

from config.settings import Settings, get_settings
from src.extract.api_extractor import APIExtractionResult
from src.load.metadata_loader import (
    complete_pipeline_run,
    get_watermark,
    start_pipeline_run,
    upsert_watermark,
)
from src.load.staging_loader import load_staging_tables
from src.load.warehouse_loader import (
    WarehouseLoadError,
    filter_incremental_records,
    load_warehouse,
)
from src.main import main as cli_main
from src.pipeline import PipelineRunSummary, run_pipeline
from tests.conftest import assert_safe_test_database


class _FakeConn:
    """Minimal connection stub to test the DB safety guard against non-test DBs."""

    def __init__(self, db_name: str) -> None:
        self._db_name = db_name

    def execute(self, _stmt):
        class _Scalar:
            def __init__(self, val: str) -> None:
                self._val = val

            def scalar_one(self) -> str:
                return self._val

        return _Scalar(self._db_name)


def _sample_products_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "product_id": 1,
                "title": "Mascara",
                "category": "beauty",
                "brand": "Essence",
                "sku": "SKU-1",
                "unit_price": 9.99,
                "discount_percentage": 10.0,
                "rating": 4.2,
                "stock": 50,
                "availability_status": "In Stock",
                "source_created_at": datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc),
                "source_updated_at": datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc),
            },
            {
                "product_id": 2,
                "title": "Lipstick",
                "category": "beauty",
                "brand": "Generic",
                "sku": "SKU-2",
                "unit_price": 14.99,
                "discount_percentage": 0.0,
                "rating": 4.5,
                "stock": 30,
                "availability_status": "In Stock",
                "source_created_at": datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc),
                "source_updated_at": datetime(2026, 1, 12, 12, 0, tzinfo=timezone.utc),
            },
        ]
    )


def _sample_customers_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "customer_id": "CUST-0001",
                "full_name": "Aarav Sharma",
                "email": "aarav@example.com",
                "city": "Bengaluru",
                "country": "India",
                "segment": "Retail",
                "signup_date": date(2024, 5, 1),
                "source_updated_at": datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc),
            }
        ]
    )


def _sample_orders_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "order_id": "ORD-1001",
                "order_item_id": 1,
                "customer_id": "CUST-0001",
                "product_id": 1,
                "order_date": date(2026, 1, 15),
                "quantity": 2,
                "unit_price": 9.99,
                "discount_amount": 0.0,
                "net_amount": 19.98,
                "order_status": "completed",
                "updated_at": datetime(2026, 1, 15, 10, 30, tzinfo=timezone.utc),
            },
            {
                "order_id": "ORD-1001",
                "order_item_id": 2,
                "customer_id": "CUST-0001",
                "product_id": 2,
                "order_date": date(2026, 1, 15),
                "quantity": 1,
                "unit_price": 14.99,
                "discount_amount": 1.0,
                "net_amount": 13.99,
                "order_status": "completed",
                "updated_at": datetime(2026, 1, 15, 10, 30, tzinfo=timezone.utc),
            },
        ]
    )


def test_database_safety_guard_refuses_non_test_db() -> None:
    with pytest.raises(RuntimeError, match="SAFETY ABORT"):
        assert_safe_test_database(_FakeConn("pipecraft"))  # type: ignore[arg-type]


def test_staging_inserts_and_empty_dataframe_handling(test_db_engine) -> None:
    with test_db_engine.begin() as conn:
        counts = load_staging_tables(
            conn,
            _sample_products_df(),
            _sample_customers_df(),
            _sample_orders_df(),
        )
        assert counts == {"products": 2, "customers": 1, "orders": 2}

        stg_ord = conn.execute(text("SELECT COUNT(*) FROM staging.stg_orders;")).scalar_one()
        assert stg_ord == 2

    with test_db_engine.begin() as conn:
        empty_counts = load_staging_tables(
            conn,
            _sample_products_df().iloc[0:0],
            _sample_customers_df().iloc[0:0],
            _sample_orders_df().iloc[0:0],
        )
        assert empty_counts == {"products": 0, "customers": 0, "orders": 0}
        assert conn.execute(text("SELECT COUNT(*) FROM staging.stg_orders;")).scalar_one() == 0


def test_warehouse_upserts_multi_item_idempotency_and_updates(test_db_engine) -> None:
    products_df = _sample_products_df()
    customers_df = _sample_customers_df()
    orders_df = _sample_orders_df()

    # First load
    with test_db_engine.begin() as conn:
        res1 = load_warehouse(conn, products_df, customers_df, orders_df)
        assert (res1.products_upserted, res1.customers_upserted, res1.facts_upserted) == (2, 1, 2)

    # Duplicate load with unchanged data -> zero duplicate rows
    with test_db_engine.begin() as conn:
        load_warehouse(conn, products_df, customers_df, orders_df)
        prod_cnt = conn.execute(text("SELECT COUNT(*) FROM warehouse.dim_products;")).scalar_one()
        cust_cnt = conn.execute(text("SELECT COUNT(*) FROM warehouse.dim_customers;")).scalar_one()
        fact_cnt = conn.execute(text("SELECT COUNT(*) FROM warehouse.fact_sales;")).scalar_one()
        assert (prod_cnt, cust_cnt, fact_cnt) == (2, 1, 2)

    # Update customer city and product price -> updates existing rows without duplicating
    updated_customers = customers_df.copy()
    updated_customers.loc[0, "city"] = "Mumbai"
    updated_products = products_df.copy()
    updated_products.loc[0, "unit_price"] = 11.99

    with test_db_engine.begin() as conn:
        load_warehouse(conn, updated_products, updated_customers, orders_df)
        city = conn.execute(
            text("SELECT city FROM warehouse.dim_customers WHERE customer_id = 'CUST-0001';")
        ).scalar_one()
        price = float(
            conn.execute(
                text("SELECT unit_price FROM warehouse.dim_products WHERE product_id = 1;")
            ).scalar_one()
        )
        assert city == "Mumbai"
        assert price == 11.99
        assert conn.execute(text("SELECT COUNT(*) FROM warehouse.dim_customers;")).scalar_one() == 1


def test_warehouse_fk_resolution_failure_rolls_back(test_db_engine) -> None:
    bad_orders = _sample_orders_df().iloc[[0]].copy()
    bad_orders.loc[0, "product_id"] = 9999  # not in dim_products

    with pytest.raises(WarehouseLoadError, match="Cannot resolve product_key"):
        with test_db_engine.begin() as conn:
            load_warehouse(conn, _sample_products_df(), _sample_customers_df(), bad_orders)

    # Transaction rolled back: dim_products must still be empty
    with test_db_engine.begin() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM warehouse.dim_products;")).scalar_one() == 0


def test_watermarks_and_incremental_tie_handling(test_db_engine) -> None:
    t1 = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 12, 12, 0, tzinfo=timezone.utc)

    with test_db_engine.begin() as conn:
        assert get_watermark(conn, "products") is None
        upsert_watermark(conn, "products", t1)
        assert get_watermark(conn, "products") == t1
        upsert_watermark(conn, "products", t2)
        assert get_watermark(conn, "products") == t2

    df = pd.DataFrame(
        [
            {"id": 1, "ts": datetime(2026, 1, 9, 12, 0, tzinfo=timezone.utc)},
            {"id": 2, "ts": t1},  # exact tie -> must be included
            {"id": 3, "ts": t2},
        ]
    )
    filtered = filter_incremental_records(df, "ts", t1)
    assert list(filtered["id"]) == [2, 3]


def test_pipeline_end_to_end_and_failure_rollback(
    test_db_engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg: Settings = replace(
        get_settings(),
        raw_data_dir=tmp_path / "raw",
        rejected_data_dir=tmp_path / "rejected",
    )

    cust_csv = tmp_path / "customers.csv"
    pd.DataFrame(
        [
            {
                "customer_id": "CUST-0001",
                "full_name": "Aarav Sharma",
                "email": "aarav@example.com",
                "city": "Bengaluru",
                "country": "India",
                "segment": "Retail",
                "signup_date": "2024-05-01",
                "updated_at": "2026-01-05T09:00:00+00:00",
            }
        ]
    ).to_csv(cust_csv, index=False)

    ord_csv = tmp_path / "orders.csv"
    pd.DataFrame(
        [
            {
                "order_id": "ORD-1001",
                "order_item_id": 1,
                "customer_id": "CUST-0001",
                "product_id": 1,
                "order_date": "2026-01-15",
                "quantity": 2,
                "unit_price": 9.99,
                "discount_amount": 0.0,
                "order_status": "completed",
                "updated_at": "2026-01-15T10:30:00+00:00",
            }
        ]
    ).to_csv(ord_csv, index=False)

    fake_api_result = APIExtractionResult(
        records=[
            {
                "id": 1,
                "title": "Mascara",
                "category": "beauty",
                "brand": "Essence",
                "sku": "SKU-1",
                "price": 9.99,
                "discountPercentage": 10.0,
                "rating": 4.2,
                "stock": 50,
                "availabilityStatus": "In Stock",
                "meta": {
                    "createdAt": "2026-01-01T08:00:00+00:00",
                    "updatedAt": "2026-01-10T12:00:00+00:00",
                },
            }
        ],
        snapshot_path=tmp_path / "raw" / "products_fake.json",
        total_reported=1,
    )
    monkeypatch.setattr("src.services.etl_service.extract_products", lambda settings=None: fake_api_result)

    # Run 1: succeeds
    summary1 = run_pipeline(
        mode="incremental",
        use_test_db=True,
        settings=cfg,
        customers_csv_path=cust_csv,
        orders_csv_path=ord_csv,
    )
    assert summary1.status == "success"
    assert summary1.warehouse_counts == {"products": 1, "customers": 1, "facts": 1}

    # Run 2: controlled failure during warehouse load -> watermark must stay at T1
    def _boom(*_args, **_kwargs):
        raise RuntimeError("Simulated warehouse failure")

    monkeypatch.setattr("src.services.etl_service.load_warehouse", _boom)
    with pytest.raises(RuntimeError, match="Simulated warehouse failure"):
        run_pipeline(
            mode="incremental",
            use_test_db=True,
            settings=cfg,
            customers_csv_path=cust_csv,
            orders_csv_path=ord_csv,
        )

    with test_db_engine.begin() as conn:
        runs = conn.execute(
            text("SELECT status, error_message FROM metadata.etl_pipeline_runs ORDER BY run_id;")
        ).all()
        assert len(runs) == 2
        assert runs[0][0] == "success"
        assert runs[1][0] == "failed"
        assert "Simulated warehouse failure" in runs[1][1]
        assert get_watermark(conn, "orders") == datetime(2026, 1, 15, 10, 30, tzinfo=timezone.utc)


def test_cli_main_success_and_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_summary = PipelineRunSummary(
        run_id=1,
        run_code="run_test",
        status="success",
        mode="incremental",
        extracted_counts={"products": 1, "customers": 1, "orders": 1},
        valid_counts={"products": 1, "customers": 1, "orders": 1},
        rejected_counts={"products": 0, "customers": 0, "orders": 0},
        staging_counts={"products": 1, "customers": 1, "orders": 1},
        warehouse_counts={"products": 1, "customers": 1, "facts": 1},
        quarantine_paths={"products": None, "customers": None, "orders": None},
        watermarks={"products": None, "customers": None, "orders": None},
    )
    monkeypatch.setattr("src.main.run_pipeline", lambda mode, settings: fake_summary)
    assert cli_main(["run"]) == 0

    def _fail(mode, settings):
        raise RuntimeError("CLI boom")

    monkeypatch.setattr("src.main.run_pipeline", _fail)
    assert cli_main(["run"]) == 1
