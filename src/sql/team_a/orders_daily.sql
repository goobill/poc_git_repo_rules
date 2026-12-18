USE CATALOG IDENTIFIER(:catalog);
USE SCHEMA IDENTIFIER(:schema);

CREATE OR REPLACE TABLE orders_daily USING DELTA AS
SELECT
  order_date,
  count(*) AS paid_orders,
  sum(amount) AS revenue
FROM orders_clean
WHERE status = 'paid'
GROUP BY order_date;
