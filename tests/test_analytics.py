"""Tests for project-scoped Retail Analytics endpoint and PostgreSQL isolation on pipecraft_test."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from fastapi.testclient import TestClient
import pandas as pd
from sqlalchemy import text

from backend.app.config import get_backend_settings
from backend.app.dependencies import get_platform_repo
from backend.app.main import create_app
from backend.app.repositories.platform_repo import InMemoryPlatformRepository
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository
from src.load.warehouse_loader import load_warehouse


def _cleanup_analytics_workspaces(engine, workspace_ids: list[int]) -> None:
    if not workspace_ids:
        return
    with engine.begin() as conn:
        for ws_id in workspace_ids:
            conn.execute(
                text("DELETE FROM warehouse.fact_sales WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM warehouse.dim_products WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM warehouse.dim_customers WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.audit_logs WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.projects WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
            conn.execute(
                text(
                    "UPDATE platform.workspaces SET owner_user_id = NULL WHERE workspace_id = :ws_id"
                ),
                {"ws_id": ws_id},
            )
            conn.execute(
                text("DELETE FROM platform.workspaces WHERE workspace_id = :ws_id"),
                {"ws_id": ws_id},
            )
        conn.execute(
            text("DELETE FROM platform.users WHERE email LIKE 'an-test-%@example.com'")
        )


def test_analytics_memory_mode_returns_503_and_requires_auth() -> None:
    mem_repo = InMemoryPlatformRepository()
    settings = replace(get_backend_settings(), platform_persistence="memory")
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: mem_repo

    with TestClient(app) as client:
        assert client.get("/api/v1/projects/1/analytics/overview").status_code == 401
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "an-mem@example.com",
                "password": "Password123!",
                "full_name": "Analytics Mem",
                "workspace_name": "Analytics Mem WS",
            },
        )
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        proj_id = client.post(
            "/api/v1/projects", headers=headers, json={"name": "Analytics Mem Proj"}
        ).json()["project_id"]

        res = client.get(f"/api/v1/projects/{proj_id}/analytics/overview", headers=headers)
        assert res.status_code == 503
        assert res.json()["detail"]["code"] == "ANALYTICS_UNAVAILABLE"


def test_analytics_aggregations_isolation_and_date_filtering(test_db_engine) -> None:
    repo = SqlAlchemyPlatformRepository(test_db_engine)
    settings = replace(get_backend_settings(), platform_persistence="postgres")
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo

    created_ws_ids: list[int] = []
    try:
        with TestClient(app) as client:
            reg_a = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "an-test-a@example.com",
                    "password": "Password123!",
                    "full_name": "Analytics A",
                    "workspace_name": "Analytics WS A",
                },
            )
            ws_a = reg_a.json()["user"]["workspace_id"]
            created_ws_ids.append(ws_a)
            headers_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}

            reg_b = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "an-test-b@example.com",
                    "password": "Password123!",
                    "full_name": "Analytics B",
                    "workspace_name": "Analytics WS B",
                },
            )
            ws_b = reg_b.json()["user"]["workspace_id"]
            created_ws_ids.append(ws_b)
            headers_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

            proj_a1 = client.post(
                "/api/v1/projects", headers=headers_a, json={"name": "Analytics A1"}
            ).json()["project_id"]
            proj_a2 = client.post(
                "/api/v1/projects", headers=headers_a, json={"name": "Analytics A2"}
            ).json()["project_id"]
            proj_empty = client.post(
                "/api/v1/projects", headers=headers_a, json={"name": "Analytics Empty"}
            ).json()["project_id"]

            with test_db_engine.begin() as conn:
                load_warehouse(
                    conn,
                    products_df=pd.DataFrame(
                        [
                            {
                                "product_id": 101,
                                "title": "Espresso",
                                "category": "Beverages",
                                "brand": "Roast",
                                "sku": "S1",
                                "unit_price": 250.0,
                                "discount_percentage": 5.0,
                                "rating": 4.7,
                                "stock": 40,
                                "availability_status": "In Stock",
                                "source_created_at": None,
                                "source_updated_at": None,
                            },
                            {
                                "product_id": 102,
                                "title": "Grinder",
                                "category": "Appliances",
                                "brand": "Grind",
                                "sku": "S2",
                                "unit_price": 1500.0,
                                "discount_percentage": 0.0,
                                "rating": 4.5,
                                "stock": 12,
                                "availability_status": "In Stock",
                                "source_created_at": None,
                                "source_updated_at": None,
                            },
                            {
                                "product_id": 103,
                                "title": "Kettle",
                                "category": "Appliances",
                                "brand": "Boil",
                                "sku": "S3",
                                "unit_price": 900.0,
                                "discount_percentage": 10.0,
                                "rating": 4.2,
                                "stock": 8,
                                "availability_status": "Low Stock",
                                "source_created_at": None,
                                "source_updated_at": None,
                            },
                        ]
                    ),
                    customers_df=pd.DataFrame(
                        [
                            {
                                "customer_id": "CUST-1",
                                "full_name": "Alice",
                                "email": "alice@example.com",
                                "city": "Bengaluru",
                                "country": "India",
                                "segment": "Consumer",
                                "signup_date": date(2025, 1, 15),
                                "source_updated_at": None,
                            },
                            {
                                "customer_id": "CUST-2",
                                "full_name": "Bob",
                                "email": "bob@example.com",
                                "city": "Mumbai",
                                "country": "India",
                                "segment": "Corporate",
                                "signup_date": date(2025, 2, 20),
                                "source_updated_at": None,
                            },
                        ]
                    ),
                    orders_df=pd.DataFrame(
                        [
                            {
                                "order_id": "ORD-1",
                                "order_item_id": 1,
                                "customer_id": "CUST-1",
                                "product_id": 101,
                                "order_date": date(2026, 1, 10),
                                "quantity": 2,
                                "unit_price": 250.0,
                                "discount_amount": 25.0,
                                "net_amount": 475.0,
                                "order_status": "completed",
                                "updated_at": None,
                            },
                            {
                                "order_id": "ORD-1",
                                "order_item_id": 2,
                                "customer_id": "CUST-1",
                                "product_id": 102,
                                "order_date": date(2026, 1, 10),
                                "quantity": 1,
                                "unit_price": 1500.0,
                                "discount_amount": 0.0,
                                "net_amount": 1500.0,
                                "order_status": "completed",
                                "updated_at": None,
                            },
                            {
                                "order_id": "ORD-2",
                                "order_item_id": 1,
                                "customer_id": "CUST-2",
                                "product_id": 103,
                                "order_date": date(2026, 2, 1),
                                "quantity": 1,
                                "unit_price": 900.0,
                                "discount_amount": 90.0,
                                "net_amount": 810.0,
                                "order_status": "pending",
                                "updated_at": None,
                            },
                        ]
                    ),
                    workspace_id=ws_a,
                    project_id=proj_a1,
                )

                # Overlapping IDs in Project A2
                load_warehouse(
                    conn,
                    products_df=pd.DataFrame(
                        [
                            {
                                "product_id": 101,
                                "title": "A2 Tea",
                                "category": "Tea",
                                "brand": "Leaf",
                                "sku": "S-A2",
                                "unit_price": 120.0,
                                "discount_percentage": 0.0,
                                "rating": 4.9,
                                "stock": 99,
                                "availability_status": "In Stock",
                                "source_created_at": None,
                                "source_updated_at": None,
                            }
                        ]
                    ),
                    customers_df=pd.DataFrame(
                        [
                            {
                                "customer_id": "CUST-1",
                                "full_name": "Zara",
                                "email": "zara@example.com",
                                "city": "Delhi",
                                "country": "India",
                                "segment": "VIP",
                                "signup_date": date(2025, 3, 1),
                                "source_updated_at": None,
                            }
                        ]
                    ),
                    orders_df=pd.DataFrame(
                        [
                            {
                                "order_id": "ORD-1",
                                "order_item_id": 1,
                                "customer_id": "CUST-1",
                                "product_id": 101,
                                "order_date": date(2026, 3, 5),
                                "quantity": 5,
                                "unit_price": 120.0,
                                "discount_amount": 0.0,
                                "net_amount": 600.0,
                                "order_status": "completed",
                                "updated_at": None,
                            }
                        ]
                    ),
                    workspace_id=ws_a,
                    project_id=proj_a2,
                )

            # 1. Exact KPI & multi-item order aggregation checks for A1
            res = client.get(
                f"/api/v1/projects/{proj_a1}/analytics/overview", headers=headers_a
            )
            assert res.status_code == 200
            body = res.json()
            assert body["kpis"] == {
                "total_orders": 2,
                "total_order_items": 3,
                "total_units_sold": 4,
                "gross_revenue": 2900.0,
                "total_discounts": 115.0,
                "total_net_revenue": 2785.0,
                "avg_order_value": 1392.5,
            }
            assert len(body["monthly_trend"]) == 2
            assert body["top_products"][0]["product_id"] == 102
            assert round(sum(c["revenue_share_pct"] for c in body["category_performance"]), 1) == 100.0
            assert {s["segment"] for s in body["customer_segments"]} == {"Consumer", "Corporate"}
            cats_all = {c["category"]: c for c in body["category_performance"]}
            assert cats_all["Appliances"]["products_with_sales"] == 2
            assert cats_all["Beverages"]["products_with_sales"] == 1
            segs_all = {s["segment"]: s for s in body["customer_segments"]}
            assert segs_all["Consumer"]["customers_with_orders"] == 1
            assert segs_all["Corporate"]["customers_with_orders"] == 1

            # 2. Date & status filtering
            jan = client.get(
                f"/api/v1/projects/{proj_a1}/analytics/overview?date_from=2026-01-01&date_to=2026-01-31&order_status=completed",
                headers=headers_a,
            ).json()
            assert jan["kpis"]["total_orders"] == 1
            assert jan["kpis"]["total_order_items"] == 2
            assert jan["kpis"]["total_net_revenue"] == 1975.0
            # Product 103 (Kettle, sold in Feb) & CUST-2 (Corporate, ordered in Feb) excluded in Jan
            cats_jan = {c["category"]: c for c in jan["category_performance"]}
            assert cats_jan["Appliances"]["products_with_sales"] == 1
            assert [s["segment"] for s in jan["customer_segments"]] == ["Consumer"]
            assert jan["customer_segments"][0]["customers_with_orders"] == 1

            # Invalid date range
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/analytics/overview?date_from=2026-02-01&date_to=2026-01-01",
                    headers=headers_a,
                ).status_code
                == 400
            )

            # 3. Empty project returns zeroed KPIs & empty lists
            empty = client.get(
                f"/api/v1/projects/{proj_empty}/analytics/overview", headers=headers_a
            ).json()
            assert empty["kpis"]["total_orders"] == 0
            assert empty["kpis"]["total_net_revenue"] == 0.0
            assert empty["monthly_trend"] == []

            # 4. Same-workspace Proj A2 & cross-workspace User B isolation
            a2 = client.get(
                f"/api/v1/projects/{proj_a2}/analytics/overview", headers=headers_a
            ).json()
            assert a2["kpis"]["total_net_revenue"] == 600.0
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/analytics/overview", headers=headers_b
                ).status_code
                == 404
            )
    finally:
        _cleanup_analytics_workspaces(test_db_engine, created_ws_ids)
