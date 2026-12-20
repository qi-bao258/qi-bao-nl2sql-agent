"""
审计日志

与普通业务日志分开，独立写入 logs/audit.log，专记「谁在什么时间做了什么」：
- 登录成功/失败
- 认证失败（缺令牌/令牌无效）
- 权限拒绝（角色越权）
- 问数执行（操作人 + 问题摘要，不含完整问题避免敏感内容扩散）

审计事件必须能在事后回答「账户被滥用时波及了什么」，因此每条都带
username/role/ip/request_id 等结构化字段。
"""

from loguru import logger

from app.conf.app_config import app_config
from app.core.context import request_id_ctx_var

# 独立审计 sink 的标记字段：普通日志不含 audit=True，审计 sink 只收审计事件
_AUDIT_MARKER = "audit"


def _inject_audit_fields(record):
    record["extra"]["audit"] = True
    record["extra"]["request_id"] = str(request_id_ctx_var.get())


# 复用 loguru：打补丁注入审计标记，业务 logger 的输出被过滤器排除
audit_logger = logger.patch(_inject_audit_fields)

_audit_sink_bound = False


def bind_audit_sink():
    """注册独立审计文件 sink；幂等，lifespan 启动时调用一次"""

    global _audit_sink_bound
    if _audit_sink_bound:
        return
    import os
    lite=os.getenv("SHOPKEEPER_MODE")=="lite"
    path = app_config.logging.file.path or "logs"
    audit_logger.add(
        f"{path}/audit.log",
        level="INFO",
        # 只收打了审计标记的事件，业务日志不进审计文件
        filter=lambda record: record["extra"].get(_AUDIT_MARKER) is True,
        format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {extra[request_id]} | {message}",
        rotation="5 MB" if lite else "20 MB",
        retention=5 if lite else "90 days",
        encoding="utf-8",
    )
    # 审计事件同样会进入常规 console/app.log（默认 sink 不过滤），开发期排查更方便
    _audit_sink_bound = True
