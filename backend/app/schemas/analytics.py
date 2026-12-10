"""Pydantic schemas for project-scoped Retail Analytics endpoints."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel


class AnalyticsKpis(BaseModel):
    total_orders: int
    total_order_items: int
    total_units_sold: int
    gross_revenue: float
    total_discounts: float
    total_net_revenue: float
    avg_order_value: float


class MonthlyTrendPoint(BaseModel):
    sales_month: date
    total_orders: int
    total_order_items: int
    total_units_sold: int
    monthly_net_revenue: float
    monthly_discounts: float


class TopProductAnalytics(BaseModel):
    product_id: int
    title: str
    category: str
    brand: str
    order_count: int
    units_sold: int
    net_revenue: float
    avg_selling_price: float


class CategoryPerformanceItem(BaseModel):
    category: str
    products_with_sales: int
    total_orders: int
    total_units_sold: int
    total_discounts: float
    net_revenue: float
    revenue_share_pct: float


class CustomerSegmentItem(BaseModel):
    segment: str
    customers_with_orders: int
    total_orders: int
    total_units_sold: int
    net_revenue: float
    avg_order_value: float


class AnalyticsOverviewResponse(BaseModel):
    kpis: AnalyticsKpis
    monthly_trend: list[MonthlyTrendPoint]
    top_products: list[TopProductAnalytics]
    category_performance: list[CategoryPerformanceItem]
    customer_segments: list[CustomerSegmentItem]
