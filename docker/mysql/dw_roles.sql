-- 由 app/scripts/init_prod_auth.py 生成，勿手工编辑；密码来自 .env
CREATE SCHEMA IF NOT EXISTS dw_analyst;
CREATE OR REPLACE VIEW dw_analyst.dim_customer AS SELECT customer_id, CONCAT(LEFT(customer_name, 1), '**') AS customer_name, gender, member_level FROM dw.dim_customer;
CREATE OR REPLACE VIEW dw_analyst.dim_date AS SELECT * FROM dw.dim_date;
CREATE OR REPLACE VIEW dw_analyst.dim_region AS SELECT * FROM dw.dim_region;
CREATE OR REPLACE VIEW dw_analyst.dim_channel AS SELECT * FROM dw.dim_channel;
CREATE OR REPLACE VIEW dw_analyst.dim_product AS SELECT * FROM dw.dim_product;
CREATE OR REPLACE VIEW dw_analyst.fact_order AS SELECT * FROM dw.fact_order;
CREATE OR REPLACE VIEW dw_analyst.fact_refund AS SELECT * FROM dw.fact_refund;
CREATE USER IF NOT EXISTS 'dw_analyst'@'%' IDENTIFIED BY 'b37a1c5f8d2e4690a6c3f1b85d7e2a94';
ALTER USER 'dw_analyst'@'%' IDENTIFIED BY 'b37a1c5f8d2e4690a6c3f1b85d7e2a94';
GRANT SELECT, SHOW VIEW ON dw_analyst.* TO 'dw_analyst'@'%';
FLUSH PRIVILEGES;
