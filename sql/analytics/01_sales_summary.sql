-- Overall retail sales summary from the PipeCraft star schema
SELECT
    COUNT(DISTINCT fs.order_id) AS total_orders,
    COUNT(*) AS total_order_items,
    SUM(fs.quantity) AS total_units_sold,
    ROUND(SUM(fs.quantity * fs.unit_price), 2) AS gross_revenue,
    ROUND(SUM(fs.discount_amount), 2) AS total_discounts,
    ROUND(SUM(fs.net_amount), 2) AS total_net_revenue,
    ROUND(SUM(fs.net_amount) / NULLIF(COUNT(DISTINCT fs.order_id), 0), 2) AS avg_order_value
FROM warehouse.fact_sales AS fs;
