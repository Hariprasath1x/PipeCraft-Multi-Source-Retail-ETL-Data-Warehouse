"""Workspace/project-scoped Warehouse Explorer API endpoints."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status

from backend.app.dependencies import get_platform_repo, require_project_access
from backend.app.repositories.platform_repo import (
    PlatformRepository,
    ProjectRecord,
    WarehousePage,
    WarehouseUnavailableError,
)
from backend.app.schemas.warehouse import (
    CustomerSortBy,
    PaginatedWarehouseResponse,
    ProductSortBy,
    SalesSortBy,
    SortDir,
    WarehouseCustomerItem,
    WarehouseProductItem,
    WarehouseSaleItem,
)

router = APIRouter(tags=["warehouse"])


def _to_paginated_response(page_data: WarehousePage) -> PaginatedWarehouseResponse:
    return PaginatedWarehouseResponse(
        items=page_data.items,
        total=page_data.total,
        page=page_data.page,
        page_size=page_data.page_size,
        total_pages=page_data.total_pages,
    )


def _raise_unavailable(exc: WarehouseUnavailableError) -> None:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "code": "WAREHOUSE_UNAVAILABLE",
            "message": str(exc),
        },
    ) from exc


@router.get(
    "/projects/{project_id}/warehouse/products",
    response_model=PaginatedWarehouseResponse[WarehouseProductItem],
)
def list_warehouse_products(
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    search: str | None = Query(default=None, max_length=200),
    category: str | None = Query(default=None, max_length=100),
    sort_by: ProductSortBy = Query(default="product_id"),
    sort_dir: SortDir = Query(default="asc"),
) -> PaginatedWarehouseResponse[WarehouseProductItem]:
    try:
        result = repo.list_warehouse_products(
            project.workspace_id,
            project.project_id,
            page=page,
            page_size=page_size,
            search=search,
            category=category,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )
    except WarehouseUnavailableError as exc:
        _raise_unavailable(exc)
    return _to_paginated_response(result)


@router.get(
    "/projects/{project_id}/warehouse/customers",
    response_model=PaginatedWarehouseResponse[WarehouseCustomerItem],
)
def list_warehouse_customers(
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    search: str | None = Query(default=None, max_length=200),
    segment: str | None = Query(default=None, max_length=64),
    country: str | None = Query(default=None, max_length=100),
    sort_by: CustomerSortBy = Query(default="customer_id"),
    sort_dir: SortDir = Query(default="asc"),
) -> PaginatedWarehouseResponse[WarehouseCustomerItem]:
    try:
        result = repo.list_warehouse_customers(
            project.workspace_id,
            project.project_id,
            page=page,
            page_size=page_size,
            search=search,
            segment=segment,
            country=country,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )
    except WarehouseUnavailableError as exc:
        _raise_unavailable(exc)
    return _to_paginated_response(result)


@router.get(
    "/projects/{project_id}/warehouse/sales",
    response_model=PaginatedWarehouseResponse[WarehouseSaleItem],
)
def list_warehouse_sales(
    project: ProjectRecord = Depends(require_project_access),
    repo: PlatformRepository = Depends(get_platform_repo),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    order_id: str | None = Query(default=None, max_length=64),
    order_status: str | None = Query(default=None, max_length=32),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    sort_by: SalesSortBy = Query(default="order_date"),
    sort_dir: SortDir = Query(default="desc"),
) -> PaginatedWarehouseResponse[WarehouseSaleItem]:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="date_from must be on or before date_to.",
        )
    try:
        result = repo.list_warehouse_sales(
            project.workspace_id,
            project.project_id,
            page=page,
            page_size=page_size,
            order_id=order_id,
            order_status=order_status,
            date_from=date_from,
            date_to=date_to,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )
    except WarehouseUnavailableError as exc:
        _raise_unavailable(exc)
    return _to_paginated_response(result)
