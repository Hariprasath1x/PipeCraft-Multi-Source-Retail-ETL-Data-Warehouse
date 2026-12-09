"""Deterministic sample CSV dataset generator for PipeCraft."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from config.settings import get_settings
from src.utils.logger import get_logger

DEFAULT_SEED = 42
logger = get_logger(__name__)

FIRST_NAMES = [
    "Aarav", "Priya", "Rohan", "Ananya", "Vikram",
    "Meera", "Karthik", "Divya", "Siddharth", "Neha",
    "Arjun", "Kavya", "Nikhil", "Pooja", "Rahul",
    "Sneha", "Aditya", "Ishita", "Varun", "Riya",
    "Manish", "Tanvi", "Suresh", "Shreya", "Deepak",
]

LAST_NAMES = [
    "Sharma", "Patel", "Reddy", "Nair", "Verma",
    "Iyer", "Gupta", "Mehta", "Rao", "Joshi",
    "Kulkarni", "Menon", "Bhat", "Desai", "Kapoor",
    "Malhotra", "Singhal", "Chopra", "Bansal", "Agarwal",
    "Pillai", "Kaur", "Das", "Bose", "Saxena",
]

CITIES = [
    ("Bengaluru", "India"),
    ("Mumbai", "India"),
    ("Hyderabad", "India"),
    ("Pune", "India"),
    ("Chennai", "India"),
    ("Delhi", "India"),
]

SEGMENTS = ["Retail", "Premium", "Corporate"]
ORDER_STATUSES = ["completed", "completed", "completed", "shipped", "processing"]


def generate_customers_dataframe(seed: int = DEFAULT_SEED) -> pd.DataFrame:
    """Generate a deterministic customer DataFrame with controlled data-quality issues."""
    rng = random.Random(seed)
    base_signup = date(2024, 1, 15)
    rows: list[dict[str, object]] = []

    for idx in range(1, 26):
        first = FIRST_NAMES[idx - 1]
        last = LAST_NAMES[idx - 1]
        city, country = CITIES[(idx - 1) % len(CITIES)]
        segment = SEGMENTS[(idx - 1) % len(SEGMENTS)]
        signup = base_signup + timedelta(days=rng.randint(0, 500))
        updated_ts = datetime(
            signup.year,
            signup.month,
            signup.day,
            9,
            0,
            0,
            tzinfo=timezone.utc,
        ).isoformat()
        email = f"{first.lower()}.{last.lower()}@example.com"
        full_name = f"{first} {last}"

        # Controlled cleanable formatting quirk on row 2 (leading/trailing spaces & mixed case)
        if idx == 2:
            email = f"  {first.upper()}.{last.lower()}@Example.COM  "
            city = f" {city.lower()} "

        rows.append(
            {
                "customer_id": f"CUST-{idx:04d}",
                "full_name": full_name,
                "email": email,
                "city": city,
                "country": country,
                "segment": segment,
                "signup_date": signup.isoformat(),
                "updated_at": updated_ts,
            }
        )

    # Intentional data-quality issues (4 rows):
    # 1. Exact duplicate customer_id (CUST-0003)
    rows.append(dict(rows[2]))
    # 2. Missing customer_id
    rows.append(
        {
            "customer_id": "",
            "full_name": "Missing ID User",
            "email": "missing.id@example.com",
            "city": "Bengaluru",
            "country": "India",
            "segment": "Retail",
            "signup_date": "2025-02-10",
            "updated_at": "2025-02-10T09:00:00+00:00",
        }
    )
    # 3. Missing email
    rows.append(
        {
            "customer_id": "CUST-9001",
            "full_name": "No Email Customer",
            "email": "",
            "city": "Mumbai",
            "country": "India",
            "segment": "Retail",
            "signup_date": "2025-03-01",
            "updated_at": "2025-03-01T09:00:00+00:00",
        }
    )
    # 4. Invalid signup_date
    rows.append(
        {
            "customer_id": "CUST-9002",
            "full_name": "Bad Date Customer",
            "email": "bad.date@example.com",
            "city": "Pune",
            "country": "India",
            "segment": "Premium",
            "signup_date": "2025-99-99",
            "updated_at": "2025-03-05T09:00:00+00:00",
        }
    )

    return pd.DataFrame(rows)


def generate_orders_dataframe(seed: int = DEFAULT_SEED) -> pd.DataFrame:
    """Generate a deterministic multi-item orders DataFrame with controlled edge cases."""
    rng = random.Random(seed)
    base_order_date = date(2026, 1, 5)
    rows: list[dict[str, object]] = []

    # Valid DummyJSON product IDs (1..30) with realistic prices
    product_catalog = [(pid, round(rng.uniform(8.99, 149.99), 2)) for pid in range(1, 31)]

    for order_num in range(1, 21):
        order_id = f"ORD-{1000 + order_num}"
        customer_id = f"CUST-{rng.randint(1, 25):04d}"
        order_dt = base_order_date + timedelta(days=order_num * 3)
        status = ORDER_STATUSES[order_num % len(ORDER_STATUSES)]
        updated_ts = datetime(
            order_dt.year,
            order_dt.month,
            order_dt.day,
            10,
            30,
            0,
            tzinfo=timezone.utc,
        ).isoformat()

        # 2 to 3 items per order -> 45+ valid order items
        num_items = 2 if order_num % 2 == 0 else 3
        chosen_products = rng.sample(product_catalog, k=num_items)

        for item_idx, (product_id, unit_price) in enumerate(chosen_products, start=1):
            qty = rng.randint(1, 5)
            discount = round(unit_price * qty * rng.choice([0.0, 0.05, 0.10]), 2)
            rows.append(
                {
                    "order_id": order_id,
                    "order_item_id": item_idx,
                    "customer_id": customer_id,
                    "product_id": product_id,
                    "order_date": order_dt.isoformat(),
                    "quantity": qty,
                    "unit_price": unit_price,
                    "discount_amount": discount,
                    "order_status": status,
                    "updated_at": updated_ts,
                }
            )

    # Intentional data-quality issues (6 rows):
    # 1. Duplicate (order_id, order_item_id)
    rows.append(dict(rows[1]))
    # 2. Missing order_id
    rows.append(
        {
            "order_id": "",
            "order_item_id": 1,
            "customer_id": "CUST-0001",
            "product_id": 1,
            "order_date": "2026-02-15",
            "quantity": 2,
            "unit_price": 9.99,
            "discount_amount": 0.0,
            "order_status": "completed",
            "updated_at": "2026-02-15T10:30:00+00:00",
        }
    )
    # 3. Invalid quantity (zero)
    rows.append(
        {
            "order_id": "ORD-9001",
            "order_item_id": 1,
            "customer_id": "CUST-0002",
            "product_id": 2,
            "order_date": "2026-02-16",
            "quantity": 0,
            "unit_price": 19.99,
            "discount_amount": 0.0,
            "order_status": "completed",
            "updated_at": "2026-02-16T10:30:00+00:00",
        }
    )
    # 4. Invalid quantity (negative)
    rows.append(
        {
            "order_id": "ORD-9002",
            "order_item_id": 1,
            "customer_id": "CUST-0004",
            "product_id": 3,
            "order_date": "2026-02-17",
            "quantity": -3,
            "unit_price": 14.99,
            "discount_amount": 0.0,
            "order_status": "completed",
            "updated_at": "2026-02-17T10:30:00+00:00",
        }
    )
    # 5. Invalid order_date
    rows.append(
        {
            "order_id": "ORD-9003",
            "order_item_id": 1,
            "customer_id": "CUST-0005",
            "product_id": 4,
            "order_date": "not-a-date",
            "quantity": 1,
            "unit_price": 12.99,
            "discount_amount": 0.0,
            "order_status": "completed",
            "updated_at": "2026-02-18T10:30:00+00:00",
        }
    )
    # 6. Missing customer_id
    rows.append(
        {
            "order_id": "ORD-9004",
            "order_item_id": 1,
            "customer_id": "",
            "product_id": 5,
            "order_date": "2026-02-19",
            "quantity": 2,
            "unit_price": 8.99,
            "discount_amount": 0.0,
            "order_status": "shipped",
            "updated_at": "2026-02-19T10:30:00+00:00",
        }
    )

    return pd.DataFrame(rows)


def write_sample_datasets(
    output_dir: Path | None = None,
    seed: int = DEFAULT_SEED,
) -> tuple[Path, Path]:
    """Generate and write customers.csv and orders.csv to data/sample/."""
    target_dir = output_dir or get_settings().sample_data_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    customers_df = generate_customers_dataframe(seed=seed)
    orders_df = generate_orders_dataframe(seed=seed)

    customers_path = target_dir / "customers.csv"
    orders_path = target_dir / "orders.csv"

    customers_df.to_csv(customers_path, index=False)
    orders_df.to_csv(orders_path, index=False)

    logger.info(
        "Generated sample datasets: %s (%d rows), %s (%d rows)",
        customers_path,
        len(customers_df),
        orders_path,
        len(orders_df),
    )
    return customers_path, orders_path


if __name__ == "__main__":
    write_sample_datasets()
