SET NAMES utf8mb4;
CREATE DATABASE meta DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;
GRANT ALL PRIVILEGES ON meta.* TO 'didilili'@'%';

USE meta;

DROP TABLE IF EXISTS table_info;
CREATE TABLE table_info
(
    id          VARCHAR(64) PRIMARY KEY COMMENT '表编号',
    name        VARCHAR(128) COMMENT '表名称',
    role        VARCHAR(32) COMMENT '表类型(fact/dim)',
    description TEXT COMMENT '表描述'
);



DROP TABLE IF EXISTS column_info;
CREATE TABLE column_info
(
    id          VARCHAR(64) PRIMARY KEY COMMENT '列编号',
    name        VARCHAR(128) COMMENT '列名称',
    type        VARCHAR(64) COMMENT '数据类型',
    role        VARCHAR(32) COMMENT '列类型(primary_key,foreign_key,measure,dimension)',
    examples    JSON COMMENT '数据示例',
    description TEXT COMMENT '列描述',
    alias       JSON COMMENT '列别名',
    table_id    VARCHAR(64) COMMENT '所属表编号'
);

DROP TABLE IF EXISTS metric_info;
CREATE TABLE metric_info
(
    id               VARCHAR(64) PRIMARY KEY COMMENT '指标编码',
    name             VARCHAR(128) COMMENT '指标名称',
    description      TEXT COMMENT '指标描述',
    relevant_columns JSON COMMENT '关联的列',
    alias            JSON COMMENT '指标别名'
);


DROP TABLE IF EXISTS column_metric;
CREATE TABLE column_metric
(
    column_id VARCHAR(64) COMMENT '列编号',
    metric_id VARCHAR(64) COMMENT '指标编号',
    PRIMARY KEY (column_id, metric_id)
);

-- 商品知识真相源表：外部电商公开数据的对齐结果，向量和全文索引均可由此重建
-- 已有环境的存量数据卷不会自动执行本段，需手动执行 docs/designs 同版 DDL
DROP TABLE IF EXISTS product_knowledge;
CREATE TABLE product_knowledge
(
    id             VARCHAR(64) PRIMARY KEY COMMENT '来源域名+站点商品ID的sha256，稳定可重跑',
    source_domain  VARCHAR(128) COMMENT '来源站点域名，合规审计必留',
    source_url     VARCHAR(512) COMMENT '原始页面URL',
    name           VARCHAR(256) COMMENT '商品名称',
    category       VARCHAR(128) COMMENT '对齐后的品类，对应 dim_product.category',
    brand          VARCHAR(128) COMMENT '品牌',
    attributes     JSON         COMMENT '规格属性，键在白名单内',
    description    TEXT         COMMENT '商品描述（清洗后）',
    price_range    JSON         COMMENT '价格区间 {min,max,currency,captured_at}',
    review_summary TEXT         COMMENT '评价聚合摘要（脱敏，不超过200字）',
    aliases        JSON         COMMENT '俗称/别名，向量召回语义入口',
    fingerprint    CHAR(64)     COMMENT '内容指纹（规范化品牌+名称的sha256），去重依据',
    content_hash   CHAR(64)     COMMENT '内容变化检测哈希（清洗后稳定字段的sha256），未变化复用上次对齐',
    status         VARCHAR(16)  COMMENT 'pending/active/review/excluded/inactive',
    captured_at    VARCHAR(32)  COMMENT '采集时间 ISO8601',
    updated_at     VARCHAR(32)  COMMENT '更新时间 ISO8601'
);
