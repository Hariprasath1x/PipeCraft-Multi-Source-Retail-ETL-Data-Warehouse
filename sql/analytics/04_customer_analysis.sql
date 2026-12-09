-- Customer purchase behavior and segment analysis
SELECT
    dc.customer_id,
    dc.full_name,
    dc.city,
    dc.segment,
    COUNT(DISTINCT fs.order_id) AS total_orders,
    SUM(fs.quantity) AS total_units,
    ROUND(SUM(fs.net_amount), 2) AS lifetime_net_spend,
    MIN(fs.order_date) AS first_order_date,
    MAX(fs.order_date) AS latest_order_date
FROM warehouse.fact_sales AS fs
JOIN warehouse.dim_customers AS dc
    ON fs.customer_key = dc.customer_key
GROUP BY
    dc.customer_id,
    dc.full_name,
    dc.city,
    dc.segment
ORDER BY
    lifetime_net_spend DESC,
    total_orders DESC;
