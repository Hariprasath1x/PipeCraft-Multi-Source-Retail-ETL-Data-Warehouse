"""Deterministic generator and validator for sample_data/retail_demo CSVs."""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.services.csv_inspector import validate_column_mapping  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
RNG = random.Random(42)

CATEGORIES = ["Electronics", "Home & Kitchen", "Apparel", "Sports", "Books"]
BRANDS = ["NordicCraft", "ApexGear", "Veloce", "LoomWorks", "TerraHome"]
CITIES = [
    ("Pune", "India"),
    ("Bengaluru", "India"),
    ("Mumbai", "India"),
    ("Austin", "USA"),
    ("Seattle", "USA"),
    ("London", "UK"),
]
SEGMENTS = ["Retail", "Wholesale", "Enterprise", "VIP"]
FIRST_NAMES = ["Aarav", "Diya", "Rohan", "Meera", "Kabir", "Ananya", "Vikram", "Sana"]
LAST_NAMES = ["Sharma", "Patel", "Nair", "Iyer", "Verma", "Kulkarni", "Mehta", "Rao"]
STATUSES = ["completed", "completed", "completed", "shipped", "processing"]


def generate() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. products.csv (100 rows)
    products = []
    for pid in range(1, 101):
        cat = CATEGORIES[(pid - 1) % len(CATEGORIES)]
        brand = BRANDS[(pid - 1) % len(BRANDS)]
        price = round(RNG.uniform(8.0, 250.0), 2)
        stock = RNG.randint(5, 200)
        disc = round(RNG.choice([0.0, 5.0, 10.0, 15.0]), 2)
        rating = round(RNG.uniform(3.5, 5.0), 2)
        products.append({
            "product_id": pid,
            "title": f"{brand} {cat.split()[0]} Item {pid}",
            "unit_price": price,
            "stock": stock,
            "category": cat,
            "brand": brand,
            "sku": f"PC-{pid:04d}",
            "discount_percentage": disc,
            "rating": rating,
            "availability_status": "in_stock" if stock > 10 else "low_stock",
        })

    with (OUT_DIR / "products.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(products[0].keys()))
        w.writeheader()
        w.writerows(products)

    # 2. customers.csv (250 rows)
    customers = []
    base_signup = date(2023, 1, 1)
    for cid_num in range(1, 251):
        fn = FIRST_NAMES[(cid_num - 1) % len(FIRST_NAMES)]
        ln = LAST_NAMES[((cid_num - 1) // len(FIRST_NAMES)) % len(LAST_NAMES)]
        city, country = CITIES[(cid_num - 1) % len(CITIES)]
        signup = base_signup + timedelta(days=RNG.randint(0, 700))
        customers.append({
            "customer_id": f"CUST-{cid_num:04d}",
            "full_name": f"{fn} {ln}",
            "email": f"customer{cid_num:04d}@example.com",
            "city": city,
            "country": country,
            "segment": SEGMENTS[(cid_num - 1) % len(SEGMENTS)],
            "signup_date": signup.isoformat(),
        })

    with (OUT_DIR / "customers.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(customers[0].keys()))
        w.writeheader()
        w.writerows(customers)

    # 3. orders.csv (1,000 order line items across 500 consistent orders)
    orders = []
    prod_price = {p["product_id"]: p["unit_price"] for p in products}
    base_order_date = date(2025, 1, 1)
    item_id = 0
    for order_num in range(1, 501):
        cust_id = f"CUST-{RNG.randint(1, 250):04d}"
        odate = base_order_date + timedelta(days=RNG.randint(0, 360))
        order_status = RNG.choice(STATUSES)
        updated = datetime(odate.year, odate.month, odate.day, 12, 0, 0, tzinfo=timezone.utc)
        for _ in range(2):
            item_id += 1
            prod_id = RNG.randint(1, 100)
            qty = RNG.randint(1, 5)
            uprice = prod_price[prod_id]
            disc = round(uprice * qty * RNG.choice([0.0, 0.0, 0.05, 0.1]), 2)
            orders.append({
                "order_id": f"ORD-{order_num:05d}",
                "order_item_id": item_id,
                "customer_id": cust_id,
                "product_id": prod_id,
                "order_date": odate.isoformat(),
                "quantity": qty,
                "unit_price": uprice,
                "discount_amount": disc,
                "order_status": order_status,
                "updated_at": updated.isoformat(),
            })

    with (OUT_DIR / "orders.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(orders[0].keys()), lineterminator="\n")
        w.writeheader()
        w.writerows(orders)


def validate() -> None:
    expected = {"products": 100, "customers": 250, "orders": 1000}
    data: dict[str, list[dict[str, str]]] = {}

    for dtype, exp_count in expected.items():
        path = OUT_DIR / f"{dtype}.csv"
        with path.open("r", newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            headers = list(reader.fieldnames or [])
            rows = list(reader)
        assert len(rows) == exp_count, f"{dtype}: expected {exp_count}, got {len(rows)}"
        missing, warnings = validate_column_mapping(dtype, headers, {h: h for h in headers})
        assert not missing, f"{dtype} missing required fields: {missing}"
        data[dtype] = rows

    prod_ids = {int(r["product_id"]) for r in data["products"]}
    cust_ids = {r["customer_id"] for r in data["customers"]}
    item_ids = {int(r["order_item_id"]) for r in data["orders"]}
    assert len(prod_ids) == 100
    assert len(cust_ids) == 250
    assert len(item_ids) == 1000

    order_meta: dict[str, tuple[set[str], set[str], set[str]]] = {}
    for r in data["orders"]:
        assert r["customer_id"] in cust_ids
        assert int(r["product_id"]) in prod_ids
        assert int(r["quantity"]) > 0
        assert float(r["unit_price"]) > 0
        assert float(r["discount_amount"]) >= 0
        oid = r["order_id"]
        if oid not in order_meta:
            order_meta[oid] = (set(), set(), set())
        order_meta[oid][0].add(r["customer_id"])
        order_meta[oid][1].add(r["order_date"])
        order_meta[oid][2].add(r["order_status"])

    for oid, (custs, dates, statuses) in order_meta.items():
        assert len(custs) == 1, f"{oid} has multiple customers: {custs}"
        assert len(dates) == 1, f"{oid} has multiple dates: {dates}"
        assert len(statuses) == 1, f"{oid} has multiple statuses: {statuses}"

    print(f"VALIDATION_PASSED: products=100, customers=250, orders=1000, unique_orders={len(order_meta)}, fk_integrity=100%, order_consistency=100%")


if __name__ == "__main__":
    generate()
    validate()
