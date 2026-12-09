-- Revenue, discount, and order volume breakdown by product category
SELECT
    dp.category,
    COUNT(DISTINCT dp.product_key) AS active_products,
    COUNT(DISTINCT fs.order_id) AS total_orders,
    SUM(fs.quantity) AS total_units_sold,
    ROUND(SUM(fs.discount_amount), 2) AS total_discounts,
    ROUND(SUM(fs.net_amount), 2) AS net_revenue,
    ROUND(
        100.0 * SUM(fs.net_amount) / NULLIF(SUM(SUM(fs.net_amount)) OVER (), 0),
        2
    ) AS revenue_share_pct
FROM warehouse.fact_sales AS fs
JOIN warehouse.dim_products AS dp
    ON fs.product_key = dp.product_key
GROUP BY
    dp.category
ORDER BY
    net_revenue DESC;
