-- Monthly sales trend using DATE_TRUNC on order_date
SELECT
    DATE_TRUNC('month', fs.order_date)::DATE AS sales_month,
    COUNT(DISTINCT fs.order_id) AS total_orders,
    COUNT(*) AS total_line_items,
    SUM(fs.quantity) AS total_units_sold,
    ROUND(SUM(fs.net_amount), 2) AS monthly_net_revenue,
    ROUND(SUM(fs.discount_amount), 2) AS monthly_discounts
FROM warehouse.fact_sales AS fs
GROUP BY
    DATE_TRUNC('month', fs.order_date)::DATE
ORDER BY
    sales_month ASC;
