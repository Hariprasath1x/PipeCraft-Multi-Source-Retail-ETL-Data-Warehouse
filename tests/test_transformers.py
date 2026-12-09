"""Unit tests for PipeCraft Pandas transformation, validation, and quarantine."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from src.transform.coordinator import run_transformations
from src.transform.customer_transformer import transform_customers
from src.transform.order_transformer import transform_orders
from src.transform.product_transformer import transform_products


def test_customer_whitespace_email_and_date_normalization() -> None:
    df = pd.DataFrame(
        [
            {
                "customer_id": " CUST-0002 ",
                "full_name": "  Priya Patel  ",
                "email": "  PRIYA.Patel@Example.COM ",
                "city": " mumbai ",
                "country": " india ",
                "segment": " premium ",
                "signup_date": "2024-06-15",
            }
        ]
    )
    original_snapshot = df.copy(deep=True)

    result = transform_customers(df)

    assert result.input_count == 1
    assert result.valid_count == 1
    assert result.rejected_count == 0
    row = result.cleaned_df.iloc[0]
    assert row["customer_id"] == "CUST-0002"
    assert row["full_name"] == "Priya Patel"
    assert row["email"] == "priya.patel@example.com"
    assert row["city"] == "Mumbai"
    assert row["country"] == "India"
    assert row["segment"] == "Premium"
    assert row["signup_date"] == date(2024, 6, 15)
    # Raw input DataFrame must remain unmutated
    pd.testing.assert_frame_equal(df, original_snapshot)


def test_customer_rejects_missing_fields_invalid_date_and_duplicates() -> None:
    df = pd.DataFrame(
        [
            {
                "customer_id": "CUST-0001",
                "full_name": "First Valid",
                "email": "first@example.com",
                "city": "Pune",
                "country": "India",
                "segment": "Retail",
                "signup_date": "2024-01-10",
            },
            {
                "customer_id": "CUST-0001",  # duplicate
                "full_name": "Duplicate User",
                "email": "dup@example.com",
                "city": "Pune",
                "country": "India",
                "segment": "Retail",
                "signup_date": "2024-01-11",
            },
            {
                "customer_id": "",  # missing id + bad date (multiple reasons)
                "full_name": "Bad Row",
                "email": "",  # missing email
                "city": "Delhi",
                "country": "India",
                "segment": "Retail",
                "signup_date": "2025-99-99",
            },
        ]
    )

    result = transform_customers(df)

    assert result.input_count == result.valid_count + result.rejected_count == 3
    assert result.valid_count == 1
    assert result.rejected_count == 2
    assert result.cleaned_df.iloc[0]["full_name"] == "First Valid"

    dup_reasons = result.rejected_df.iloc[0]["rejection_reasons"]
    multi_reasons = result.rejected_df.iloc[1]["rejection_reasons"]
    assert "duplicate_customer_id" in dup_reasons
    assert "missing_customer_id" in multi_reasons
    assert "missing_email" in multi_reasons
    assert "invalid_signup_date" in multi_reasons


def test_product_transformer_handles_missing_brand_and_invalid_numerics() -> None:
    records = [
        {
            "id": 1,
            "title": "  Valid Mascara  ",
            "category": "Beauty",
            "brand": None,  # missing brand -> normalized to Generic
            "sku": "SKU-001",
            "price": 9.99,
            "discountPercentage": 10.0,
            "rating": 4.5,
            "stock": 25,
            "availabilityStatus": "In Stock",
            "meta": {
                "createdAt": "2025-10-09T14:47:01.588Z",
                "updatedAt": "2026-05-23T11:27:41.868Z",
            },
        },
        {
            "id": 2,
            "title": "Bad Numerics",
            "category": "Beauty",
            "brand": "Acme",
            "sku": "SKU-002",
            "price": -5.0,  # invalid price
            "discountPercentage": 150.0,  # > 100
            "rating": 7.0,  # > 5
            "stock": -1,  # negative stock
        },
        {
            "id": 1,  # duplicate product_id
            "title": "Duplicate Product",
            "category": "Beauty",
            "brand": "Acme",
            "price": 12.0,
            "stock": 10,
        },
    ]

    result = transform_products(records)

    assert result.input_count == result.valid_count + result.rejected_count == 3
    assert result.valid_count == 1
    assert result.rejected_count == 2
    assert result.cleaned_df.iloc[0]["brand"] == "Generic"
    assert result.cleaned_df.iloc[0]["title"] == "Valid Mascara"

    bad_reasons = result.rejected_df.iloc[0]["rejection_reasons"]
    assert "invalid_unit_price" in bad_reasons
    assert "invalid_discount_percentage" in bad_reasons
    assert "invalid_rating" in bad_reasons
    assert "invalid_stock" in bad_reasons
    assert "duplicate_product_id" in result.rejected_df.iloc[1]["rejection_reasons"]


def test_order_transformer_multi_item_duplicates_quantities_and_fk_checks() -> None:
    orders_df = pd.DataFrame(
        [
            # Two distinct items in same order -> both valid
            {
                "order_id": "ORD-1001",
                "order_item_id": 1,
                "customer_id": "CUST-0001",
                "product_id": 1,
                "order_date": "2026-01-10",
                "quantity": 2,
                "unit_price": 10.0,
                "discount_amount": 1.0,
                "order_status": "COMPLETED",
                "updated_at": "2026-01-10T10:00:00+00:00",
            },
            {
                "order_id": "ORD-1001",
                "order_item_id": 2,
                "customer_id": "CUST-0001",
                "product_id": 2,
                "order_date": "2026-01-10",
                "quantity": 1,
                "unit_price": 20.0,
                "discount_amount": 0.0,
                "order_status": "completed",
                "updated_at": "2026-01-10T10:00:00+00:00",
            },
            # Duplicate (ORD-1001, 2)
            {
                "order_id": "ORD-1001",
                "order_item_id": 2,
                "customer_id": "CUST-0001",
                "product_id": 2,
                "order_date": "2026-01-10",
                "quantity": 1,
                "unit_price": 20.0,
                "discount_amount": 0.0,
                "order_status": "completed",
                "updated_at": "2026-01-10T10:00:00+00:00",
            },
            # Zero quantity
            {
                "order_id": "ORD-1002",
                "order_item_id": 1,
                "customer_id": "CUST-0001",
                "product_id": 1,
                "order_date": "2026-01-11",
                "quantity": 0,
                "unit_price": 10.0,
                "discount_amount": 0.0,
                "order_status": "completed",
                "updated_at": "2026-01-11T10:00:00+00:00",
            },
            # Negative quantity + unknown customer + unknown product + bad date
            {
                "order_id": "ORD-1003",
                "order_item_id": 1,
                "customer_id": "CUST-UNKNOWN",
                "product_id": 9999,
                "order_date": "bad-date",
                "quantity": -2,
                "unit_price": 10.0,
                "discount_amount": 0.0,
                "order_status": "completed",
                "updated_at": "2026-01-12T10:00:00+00:00",
            },
        ]
    )

    result = transform_orders(
        orders_df,
        valid_customer_ids={"CUST-0001"},
        valid_product_ids={1, 2},
    )

    assert result.input_count == result.valid_count + result.rejected_count == 5
    assert result.valid_count == 2
    assert result.rejected_count == 3
    assert list(result.cleaned_df["order_item_id"]) == [1, 2]
    assert list(result.cleaned_df["net_amount"]) == [19.0, 20.0]

    assert "duplicate_order_item" in result.rejected_df.iloc[0]["rejection_reasons"]
    assert "invalid_quantity" in result.rejected_df.iloc[1]["rejection_reasons"]

    multi = result.rejected_df.iloc[2]["rejection_reasons"]
    assert "invalid_quantity" in multi
    assert "invalid_order_date" in multi
    assert "unknown_customer_id" in multi
    assert "unknown_product_id" in multi


def test_coordinator_creates_quarantine_files_and_preserves_raw(tmp_path: Path) -> None:
    products = [
        {"id": 1, "title": "Item 1", "category": "tech", "brand": "B", "price": 50.0, "stock": 5}
    ]
    customers_df = pd.DataFrame(
        [
            {
                "customer_id": "CUST-0001",
                "full_name": "Valid User",
                "email": "valid@example.com",
                "city": "Pune",
                "country": "India",
                "segment": "Retail",
                "signup_date": "2024-02-01",
            },
            {
                "customer_id": "",
                "full_name": "Invalid User",
                "email": "invalid@example.com",
                "city": "Pune",
                "country": "India",
                "segment": "Retail",
                "signup_date": "2024-02-01",
            },
        ]
    )
    orders_df = pd.DataFrame(
        [
            {
                "order_id": "ORD-1",
                "order_item_id": 1,
                "customer_id": "CUST-0001",
                "product_id": 1,
                "order_date": "2026-01-10",
                "quantity": 1,
                "unit_price": 50.0,
                "discount_amount": 0.0,
                "order_status": "completed",
                "updated_at": "2026-01-10T10:00:00+00:00",
            },
            {
                "order_id": "ORD-2",
                "order_item_id": 1,
                "customer_id": "CUST-MISSING",
                "product_id": 999,
                "order_date": "2026-01-10",
                "quantity": 1,
                "unit_price": 50.0,
                "discount_amount": 0.0,
                "order_status": "completed",
                "updated_at": "2026-01-10T10:00:00+00:00",
            },
        ]
    )

    cust_orig = customers_df.copy(deep=True)
    ord_orig = orders_df.copy(deep=True)

    batch = run_transformations(
        raw_products=products,
        raw_customers_df=customers_df,
        raw_orders_df=orders_df,
        run_id="test_run_001",
        rejected_dir=tmp_path / "rejected",
    )

    assert batch.quarantine_paths["products"] is None
    assert batch.quarantine_paths["customers"] is not None
    assert batch.quarantine_paths["orders"] is not None

    cust_q = pd.read_csv(batch.quarantine_paths["customers"])
    ord_q = pd.read_csv(batch.quarantine_paths["orders"])

    assert cust_q.iloc[0]["source_name"] == "customers"
    assert cust_q.iloc[0]["pipeline_run_id"] == "test_run_001"
    assert "missing_customer_id" in cust_q.iloc[0]["rejection_reasons"]

    assert ord_q.iloc[0]["source_name"] == "orders"
    assert ord_q.iloc[0]["pipeline_run_id"] == "test_run_001"
    assert "unknown_customer_id" in ord_q.iloc[0]["rejection_reasons"]
    assert "unknown_product_id" in ord_q.iloc[0]["rejection_reasons"]

    # Confirm raw inputs were not modified
    pd.testing.assert_frame_equal(customers_df, cust_orig)
    pd.testing.assert_frame_equal(orders_df, ord_orig)
