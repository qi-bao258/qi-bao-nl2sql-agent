"""
FastAPI 依赖组装

集中声明 API 层需要的依赖函数，把 Session、Repository、Client 和 Service
按职责组装起来。路由层只通过 Depends 声明自己需要什么对象，具体创建细节
都收敛在这里，避免 HTTP 处理函数直接感知底层基础设施。
"""

from typing import Annotated

from fastapi import Depends
from langchain_huggingface import HuggingFaceEndpointEmbeddings
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.security import AuthUser, get_current_user
from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_analyst_mysql_client_manager,
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.repositories.es.product_es_repository import ProductESRepository
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository
from app.repositories.qdrant.product_qdrant_repository import ProductQdrantRepository
from app.services.query_service import QueryService


async def get_meta_session():
    """创建一次请求内使用的元数据库 Session"""

    # yield 之后的清理逻辑由 async with 负责，FastAPI 会在请求结束后继续执行退出流程
    async with meta_mysql_client_manager.session_factory() as meta_session:
        yield meta_session


async def get_meta_mysql_repository(
    session: Annotated[AsyncSession, Depends(get_meta_session)],
) -> MetaMySQLRepository:
    """基于请求级 Session 创建元数据仓储"""

    return MetaMySQLRepository(session)


async def get_embedding_client() -> HuggingFaceEndpointEmbeddings:
    """获取应用启动阶段初始化好的 Embedding 客户端"""

    return embedding_client_manager.client


async def get_dw_session(
    user: Annotated[AuthUser, Depends(get_current_user)],
):
    """按当前用户角色创建数仓 Session（M4 数据权限的落地点）

    - admin  -> dw 库全量表（dw_readonly 只读账号）
    - analyst -> dw_analyst schema（只含脱敏视图，PII 列物理不存在）
    LLM 生成的 SQL 只写表名不带 schema 前缀，连接默认 schema 由账号决定，
    因此权限切换对整条问数链路完全透明。
    """

    manager = (
        dw_mysql_client_manager if user.is_admin else dw_analyst_mysql_client_manager
    )
    async with manager.session_factory() as dw_session:
        yield dw_session


async def get_dw_mysql_repository(
    session: Annotated[AsyncSession, Depends(get_dw_session)],
) -> DWMySQLRepository:
    """基于请求级 Session 创建数仓仓储"""

    return DWMySQLRepository(session)


async def get_column_qdrant_repository() -> ColumnQdrantRepository:
    """创建字段向量检索仓储"""

    return ColumnQdrantRepository(qdrant_client_manager.client)


async def get_metric_qdrant_repository() -> MetricQdrantRepository:
    """创建指标向量检索仓储"""

    return MetricQdrantRepository(qdrant_client_manager.client)


async def get_value_es_repository() -> ValueESRepository:
    """创建字段取值全文检索仓储"""

    return ValueESRepository(es_client_manager.client)


async def get_product_qdrant_repository() -> ProductQdrantRepository:
    """创建商品知识向量检索仓储"""

    return ProductQdrantRepository(qdrant_client_manager.client)


async def get_product_es_repository() -> ProductESRepository:
    """创建商品知识全文检索仓储"""

    return ProductESRepository(es_client_manager.client)


async def get_explain_dw_mysql_repository() -> DWMySQLRepository:
    """EXPLAIN 校验专用数仓仓储：始终走 admin 只读连接的全量基表

    MySQL 对视图 EXPLAIN 会校验 invoker 对底层表的权限（错误 1345），受限角色
    无法对视图 EXPLAIN；视图与基表同名同构，用全量连接校验语义等价，
    真正的查询执行仍走 get_dw_mysql_repository 的角色连接。
    """

    async with dw_mysql_client_manager.session_factory() as dw_session:
        yield DWMySQLRepository(dw_session)


async def get_query_service(
    meta_mysql_repository: Annotated[
        MetaMySQLRepository, Depends(get_meta_mysql_repository)
    ],
    embedding_client: Annotated[
        HuggingFaceEndpointEmbeddings, Depends(get_embedding_client)
    ],
    dw_mysql_repository: Annotated[DWMySQLRepository, Depends(get_dw_mysql_repository)],
    explain_dw_repository: Annotated[
        DWMySQLRepository, Depends(get_explain_dw_mysql_repository)
    ],
    column_qdrant_repository: Annotated[
        ColumnQdrantRepository, Depends(get_column_qdrant_repository)
    ],
    metric_qdrant_repository: Annotated[
        MetricQdrantRepository, Depends(get_metric_qdrant_repository)
    ],
    value_es_repository: Annotated[ValueESRepository, Depends(get_value_es_repository)],
    product_qdrant_repository: Annotated[
        ProductQdrantRepository, Depends(get_product_qdrant_repository)
    ],
    product_es_repository: Annotated[
        ProductESRepository, Depends(get_product_es_repository)
    ],
) -> QueryService:
    """组装一次查询所需的业务服务"""

    # QueryService 只接收已经创建好的依赖对象，本身不关心这些对象来自 MySQL、Qdrant 还是 ES
    return QueryService(
        meta_mysql_repository=meta_mysql_repository,
        embedding_client=embedding_client,
        dw_mysql_repository=dw_mysql_repository,
        explain_dw_repository=explain_dw_repository,
        column_qdrant_repository=column_qdrant_repository,
        metric_qdrant_repository=metric_qdrant_repository,
        value_es_repository=value_es_repository,
        product_qdrant_repository=product_qdrant_repository,
        product_es_repository=product_es_repository,
    )
