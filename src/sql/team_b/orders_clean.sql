USE CATALOG IDENTIFIER(:catalog);
USE SCHEMA IDENTIFIER(:schema);

CREATE OR REPLACE TABLE team_b_orders_clean USING DELTA AS
SELECT
  order_id,
  order_date,
  lower(trim(status)) AS status,
  CAST(amount AS DECIMAL(18, 2)) AS amount
FROM team_b_orders_raw;
