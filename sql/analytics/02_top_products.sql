-- Top 10 products by net revenue and units sold
SELECT
    dp.product_id,
    dp.title,
    dp.category,
    dp.brand,
    COUNT(DISTINCT fs.order_id) AS order_count,
    SUM(fs.quantity) AS units_sold,
    ROUND(SUM(fs.net_amount), 2) AS net_revenue,
    ROUND(AVG(fs.unit_price), 2) AS avg_selling_price
FROM warehouse.fact_sales AS fs
JOIN warehouse.dim_products AS dp
    ON fs.product_key = dp.product_key
GROUP BY
    dp.product_id,
    dp.title,
    dp.category,
    dp.brand
ORDER BY
    net_revenue DESC,
    units_sold DESC
LIMIT 10;
