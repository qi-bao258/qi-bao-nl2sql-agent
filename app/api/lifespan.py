"""
FastAPI 应用生命周期管理

负责在服务启动时初始化外部客户端，在服务关闭时释放连接资源。
这些客户端是应用级资源，适合在 lifespan 中创建一次并复用，而不是每个请求
重复初始化。
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.agent.graph import init_checkpointer
from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_analyst_mysql_client_manager,
    dw_mysql_client_manager,
    dw_write_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.conf.app_config import app_config
from app.core.audit import bind_audit_sink


@asynccontextmanager
async def lifespan(app: FastAPI):
    """管理应用启动和关闭两个阶段的外部资源"""

    # 审计日志 sink 必须最先就位：随后的 fail-closed 检查与登录事件都要落审计
    bind_audit_sink()

    # fail-closed：生产环境缺关键安全配置时拒绝启动，而不是带病上线
    if app_config.api.env == "prod" and not app_config.api.jwt_secret:
        raise RuntimeError(
            "生产环境（APP_ENV=prod）必须配置 JWT_SECRET，拒绝以无签名密钥状态启动"
        )

    # 启动阶段：先建立各类外部服务客户端，后续依赖函数会从 manager 中取已初始化对象
    qdrant_client_manager.init()
    embedding_client_manager.init()
    es_client_manager.init()
    meta_mysql_client_manager.init()
    dw_mysql_client_manager.init()
    dw_analyst_mysql_client_manager.init()
    dw_write_mysql_client_manager.init()

    # 持久化 checkpointer：Postgres 模式下建连接池并幂等建表
    await init_checkpointer()

    # yield 之前是启动逻辑，yield 之后是关闭逻辑；中间阶段由 FastAPI 正常处理请求
    yield

    # 关闭阶段：按应用级资源统一释放连接，避免进程退出前留下未关闭的网络连接
    await qdrant_client_manager.close()
    await es_client_manager.close()
    await meta_mysql_client_manager.close()
    await dw_mysql_client_manager.close()
    await dw_analyst_mysql_client_manager.close()
    await dw_write_mysql_client_manager.close()
