"""Pydantic schemas for project-scoped Warehouse Explorer endpoints."""

from __future__ import annotations

from datetime import date, datetime
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel

T = TypeVar("T")

SortDir = Literal["asc", "desc"]
ProductSortBy = Literal["product_id", "title", "unit_price", "stock", "updated_at"]
CustomerSortBy = Literal["customer_id", "full_name", "signup_date", "updated_at"]
SalesSortBy = Literal["order_date", "net_amount", "quantity", "order_id"]


class PaginatedWarehouseResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int
    total_pages: int


class WarehouseProductItem(BaseModel):
    product_id: int
    title: str
    category: str
    brand: str
    sku: str | None
    unit_price: float
    discount_percentage: float
    rating: float | None
    stock: int
    availability_status: str | None
    updated_at: datetime


class WarehouseCustomerItem(BaseModel):
    customer_id: str
    full_name: str
    email: str
    city: str | None
    country: str | None
    segment: str | None
    signup_date: date | None
    updated_at: datetime


class WarehouseSaleItem(BaseModel):
    order_id: str
    order_item_id: int
    order_date: date
    product_id: int
    product_title: str
    product_category: str
    customer_id: str
    customer_name: str
    quantity: int
    unit_price: float
    discount_amount: float
    net_amount: float
    order_status: str
