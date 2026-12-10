"""Tests for project-scoped Warehouse Explorer APIs and PostgreSQL isolation on pipecraft_test."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from fastapi.testclient import TestClient
import pandas as pd
from sqlalchemy import text

from backend.app.config import BackendSettings, get_backend_settings
from backend.app.dependencies import get_platform_repo
from backend.app.main import create_app
from backend.app.repositories.platform_repo import InMemoryPlatformRepository
from backend.app.repositories.sqlalchemy_platform_repo import SqlAlchemyPlatformRepository
from src.load.warehouse_loader import load_warehouse


def _cleanup_warehouse_test_workspaces(engine, workspace_ids: list[int]) -> None:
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
            text("DELETE FROM platform.users WHERE email LIKE 'wh-explorer-%@example.com'")
        )


def test_warehouse_explorer_memory_mode_returns_503_and_requires_auth() -> None:
    mem_repo = InMemoryPlatformRepository()
    settings = replace(get_backend_settings(), platform_persistence="memory")
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_backend_settings] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: mem_repo

    with TestClient(app) as client:
        # Unauthenticated requests fail
        assert client.get("/api/v1/projects/1/warehouse/products").status_code == 401

        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "wh-mem@example.com",
                "password": "Password123!",
                "full_name": "Mem User",
                "workspace_name": "Mem WS",
            },
        )
        assert reg.status_code == 201
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        proj = client.post(
            "/api/v1/projects",
            headers=headers,
            json={"name": "Mem Project", "description": None},
        )
        project_id = proj.json()["project_id"]

        for endpoint in ("products", "customers", "sales"):
            res = client.get(
                f"/api/v1/projects/{project_id}/warehouse/{endpoint}",
                headers=headers,
            )
            assert res.status_code == 503
            assert res.json()["detail"]["code"] == "WAREHOUSE_UNAVAILABLE"


def test_warehouse_explorer_pagination_filters_sorting_and_isolation(test_db_engine) -> None:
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
                    "email": "wh-explorer-a@example.com",
                    "password": "Password123!",
                    "full_name": "Explorer A",
                    "workspace_name": "Explorer WS A",
                },
            )
            assert reg_a.status_code == 201
            ws_a = reg_a.json()["user"]["workspace_id"]
            created_ws_ids.append(ws_a)
            headers_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}

            reg_b = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "wh-explorer-b@example.com",
                    "password": "Password123!",
                    "full_name": "Explorer B",
                    "workspace_name": "Explorer WS B",
                },
            )
            assert reg_b.status_code == 201
            ws_b = reg_b.json()["user"]["workspace_id"]
            created_ws_ids.append(ws_b)
            headers_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

            proj_a1 = client.post(
                "/api/v1/projects", headers=headers_a, json={"name": "Proj A1"}
            ).json()["project_id"]
            proj_a2 = client.post(
                "/api/v1/projects", headers=headers_a, json={"name": "Proj A2"}
            ).json()["project_id"]
            proj_empty = client.post(
                "/api/v1/projects", headers=headers_a, json={"name": "Proj Empty"}
            ).json()["project_id"]

            # Seed overlapping natural IDs into Proj A1 and Proj A2 (same workspace)
            with test_db_engine.begin() as conn:
                load_warehouse(
                    conn,
                    products_df=pd.DataFrame(
                        [
                            {
                                "product_id": 101,
                                "title": "Project A1 Espresso",
                                "category": "Beverages",
                                "brand": "RoastA1",
                                "sku": "SKU-A1-1",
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
                                "title": "Project A1 Grinder",
                                "category": "Appliances",
                                "brand": "GrindCo",
                                "sku": "SKU-A1-2",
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
                                "title": "Project A1 Kettle",
                                "category": "Appliances",
                                "brand": "BoilCo",
                                "sku": "SKU-A1-3",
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
                                "full_name": "Alice A1",
                                "email": "alice.a1@example.com",
                                "city": "Bengaluru",
                                "country": "India",
                                "segment": "Consumer",
                                "signup_date": date(2025, 1, 15),
                                "source_updated_at": None,
                            },
                            {
                                "customer_id": "CUST-2",
                                "full_name": "Bob A1",
                                "email": "bob.a1@example.com",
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

                # Proj A2 with overlapping product_id=101, customer_id="CUST-1", order_id="ORD-1"
                load_warehouse(
                    conn,
                    products_df=pd.DataFrame(
                        [
                            {
                                "product_id": 101,
                                "title": "Project A2 Secret Tea",
                                "category": "Tea",
                                "brand": "LeafA2",
                                "sku": "SKU-A2-1",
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
                                "full_name": "Zara A2",
                                "email": "zara.a2@example.com",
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

            # 1. Empty warehouse returns valid empty paginated envelope
            empty_res = client.get(
                f"/api/v1/projects/{proj_empty}/warehouse/products", headers=headers_a
            )
            assert empty_res.status_code == 200
            assert empty_res.json() == {
                "items": [],
                "total": 0,
                "page": 1,
                "page_size": 25,
                "total_pages": 0,
            }

            # 2. Products pagination, filtering, and sorting
            p1 = client.get(
                f"/api/v1/projects/{proj_a1}/warehouse/products?page=1&page_size=2&sort_by=unit_price&sort_dir=desc",
                headers=headers_a,
            )
            assert p1.status_code == 200
            p1_body = p1.json()
            assert p1_body["total"] == 3
            assert p1_body["total_pages"] == 2
            assert [i["product_id"] for i in p1_body["items"]] == [102, 103]

            p_search = client.get(
                f"/api/v1/projects/{proj_a1}/warehouse/products?search=Espresso&category=Beverages",
                headers=headers_a,
            )
            assert p_search.status_code == 200
            assert p_search.json()["total"] == 1
            assert p_search.json()["items"][0]["title"] == "Project A1 Espresso"

            # 3. Customers pagination, filtering, and sorting
            c_res = client.get(
                f"/api/v1/projects/{proj_a1}/warehouse/customers?segment=Corporate&country=India&sort_by=full_name&sort_dir=asc",
                headers=headers_a,
            )
            assert c_res.status_code == 200
            assert c_res.json()["total"] == 1
            assert c_res.json()["items"][0]["full_name"] == "Bob A1"

            # 4. Sales pagination, filtering, sorting, and composite join correctness
            s_res = client.get(
                f"/api/v1/projects/{proj_a1}/warehouse/sales?order_id=ORD-1&order_status=completed&date_from=2026-01-01&date_to=2026-01-31&sort_by=net_amount&sort_dir=asc",
                headers=headers_a,
            )
            assert s_res.status_code == 200
            s_body = s_res.json()
            assert s_body["total"] == 2
            assert s_body["items"][0]["product_title"] == "Project A1 Espresso"
            assert s_body["items"][0]["customer_name"] == "Alice A1"

            # Same-workspace Proj A2 sees ONLY its own overlapping records
            s_a2 = client.get(
                f"/api/v1/projects/{proj_a2}/warehouse/sales", headers=headers_a
            )
            assert s_a2.status_code == 200
            assert s_a2.json()["total"] == 1
            assert s_a2.json()["items"][0]["product_title"] == "Project A2 Secret Tea"
            assert s_a2.json()["items"][0]["customer_name"] == "Zara A2"

            # 5. Cross-workspace user B cannot access project A1
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/warehouse/products", headers=headers_b
                ).status_code
                == 404
            )

            # 6. Validation errors: invalid sort_by, page_size > 100, page < 1, date_from > date_to
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/warehouse/products?sort_by=secret_col",
                    headers=headers_a,
                ).status_code
                == 422
            )
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/warehouse/products?page_size=500",
                    headers=headers_a,
                ).status_code
                == 422
            )
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/warehouse/products?page=0",
                    headers=headers_a,
                ).status_code
                == 422
            )
            assert (
                client.get(
                    f"/api/v1/projects/{proj_a1}/warehouse/sales?date_from=2026-02-01&date_to=2026-01-01",
                    headers=headers_a,
                ).status_code
                == 400
            )
    finally:
        _cleanup_warehouse_test_workspaces(test_db_engine, created_ws_ids)
