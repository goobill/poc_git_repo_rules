USE CATALOG IDENTIFIER(:catalog);
CREATE SCHEMA IF NOT EXISTS IDENTIFIER(:schema);
USE SCHEMA IDENTIFIER(:schema);

-- Replace the sample rows with a query against your source.
CREATE OR REPLACE TABLE team_b_orders_raw USING DELTA AS
SELECT
  order_id,
  order_date,
  status,
  CAST(amount AS DECIMAL(18, 2)) AS amount
FROM VALUES
  (101, DATE '2026-01-01', 'paid',      12.50),
  (102, DATE '2026-01-01', ' PAID ',    7.50),
  (103, DATE '2026-01-02', 'cancelled', 5.00),
  (104, DATE '2026-01-02', 'paid',     30.00)
AS orders(order_id, order_date, status, amount);
