-- 数据导入日志表（运维级表，不属于数仓维度/事实模型，独立于 fixtures 生成器维护）
-- 记录每一次导入批次：成功与被拒绝的批次都留痕，可回答「谁在何时导入了什么文件、结果如何」。
-- 新环境随 docker/mysql 挂载的初始化脚本自动创建；存量环境手工执行本文件即可。

CREATE TABLE IF NOT EXISTS dw.import_log (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    batch_id      VARCHAR(36)  NOT NULL COMMENT '导入批次 UUID',
    target_table  VARCHAR(64)  NOT NULL COMMENT '目标数仓表',
    file_name     VARCHAR(255) NOT NULL COMMENT '上传文件名',
    file_hash     CHAR(64)     NOT NULL COMMENT '文件 SHA256，用于识别重复上传',
    total_rows    INT          NOT NULL DEFAULT 0 COMMENT '文件数据行数',
    inserted_rows INT          NOT NULL DEFAULT 0 COMMENT '实际写入行数（拒绝时为 0）',
    success       TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '1=成功 0=被拒绝',
    error_count   INT          NOT NULL DEFAULT 0 COMMENT '问题条数',
    error_summary TEXT         NULL COMMENT '前几条错误消息摘要',
    operator      VARCHAR(64)  NOT NULL COMMENT '操作人（登录用户名）',
    duration_ms   INT          NOT NULL DEFAULT 0 COMMENT '导入耗时（毫秒）',
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    INDEX idx_import_log_target (target_table),
    INDEX idx_import_log_created (created_at),
    INDEX idx_import_log_hash (file_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='数据导入批次日志';
