#!/bin/bash
# Invoked once by the MySQL image with a new Lite volume.
(
set -eu
for pass in "$DW_DB_PASSWORD" "$DW_ANALYST_DB_PASSWORD"; do
  [[ "$pass" =~ ^[a-zA-Z0-9_-]{16,}$ ]] || exit 1
done
MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot <<SQL
CREATE SCHEMA IF NOT EXISTS dw_analyst;
CREATE OR REPLACE VIEW dw_analyst.dim_customer AS SELECT customer_id, CONCAT(LEFT(customer_name, 1), '**') AS customer_name, gender, member_level FROM dw.dim_customer;
CREATE OR REPLACE VIEW dw_analyst.dim_date AS SELECT * FROM dw.dim_date;
CREATE OR REPLACE VIEW dw_analyst.dim_region AS SELECT * FROM dw.dim_region;
CREATE OR REPLACE VIEW dw_analyst.dim_channel AS SELECT * FROM dw.dim_channel;
CREATE OR REPLACE VIEW dw_analyst.dim_product AS SELECT * FROM dw.dim_product;
CREATE OR REPLACE VIEW dw_analyst.fact_order AS SELECT * FROM dw.fact_order;
CREATE OR REPLACE VIEW dw_analyst.fact_refund AS SELECT * FROM dw.fact_refund;
CREATE USER 'dw_readonly'@'%' IDENTIFIED BY '$DW_DB_PASSWORD';
CREATE USER 'dw_analyst'@'%' IDENTIFIED BY '$DW_ANALYST_DB_PASSWORD';
GRANT SELECT, SHOW VIEW ON dw.* TO 'dw_readonly'@'%';
GRANT SELECT, SHOW VIEW ON dw_analyst.* TO 'dw_analyst'@'%';
SQL
)
