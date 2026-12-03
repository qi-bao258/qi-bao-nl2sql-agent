"""
数据总览只读查询路由

GET /api/products     返回商品知识库当前已入库的全部记录（召回层真相源），
                      供前端「查看当前数据」弹窗的知识库 Tab 展示。
GET /api/dw/overview  返回数仓各表行数概览与商品维度样例（执行层数据源），
                      供弹窗的数仓 Tab 展示；按请求角色走对应 schema，
                      analyst 自动看到脱敏视图，权限与问数链路一致。

只读：不触发采集、不写入任何存储；与查询路由同挂 JWT 门禁。
"""

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_dw_session
from app.api.security import get_current_user
from app.clients.mysql_client_manager import meta_mysql_client_manager
from app.repositories.mysql.meta.product_meta_repository import ProductMetaRepository

product_router = APIRouter(dependencies=[Depends(get_current_user)])

# 单次返回上限：数据总览场景足够，避免全量大响应
LIST_LIMIT = 200

# 数仓表行数概览的白名单：只统计这些表，且列名固定，不拼接任何外部输入
DW_TABLES = (
    "fact_order",
    "fact_refund",
    "dim_product",
    "dim_customer",
    "dim_region",
    "dim_channel",
    "dim_date",
)

# 数仓商品样例条数：弹窗展示场景不需要更多
DW_PRODUCT_SAMPLE_LIMIT = 10


def _serialize(product) -> dict:
    """实体裁剪为前端展示需要的字段"""

    return {
        "id": product.id,
        "name": product.name,
        "brand": product.brand,
        "category": product.category,
        "status": product.status,
        "price_range": product.price_range,
        "attributes": product.attributes,
        "aliases": product.aliases,
        "review_summary": product.review_summary,
        "source_domain": product.source_domain,
        "source_url": product.source_url,
        "updated_at": product.updated_at,
    }


@product_router.get("/api/products")
async def list_products():
    """列出知识库当前商品记录（最近更新优先，最多 200 条）"""

    async with meta_mysql_client_manager.session_factory() as session:
        repository = ProductMetaRepository(session)
        products = await repository.list_all(limit=LIST_LIMIT)

    return {"total": len(products), "limit": LIST_LIMIT, "products": [_serialize(p) for p in products]}


@product_router.get("/api/dw/overview")
async def dw_overview(session: AsyncSession = Depends(get_dw_session)):
    """数仓数据概览：各表行数 + 商品维度样例

    Session 由 get_dw_session 按角色注入（admin -> dw，analyst -> dw_analyst），
    权限行为与问数链路完全一致：analyst 看到的是同名脱敏视图。
    """

    # 行数统计：表名来自上方固定白名单，无注入面
    tables = []
    for table in DW_TABLES:
        result = await session.execute(text(f"SELECT COUNT(*) FROM {table}"))
        tables.append({"name": table, "rows": int(result.scalar_one())})

    # 商品维度样例：dim_product 无 PII 列，两种角色返回内容一致
    result = await session.execute(
        text(
            "SELECT product_id, product_name, category, brand "
            f"FROM dim_product ORDER BY product_id LIMIT {DW_PRODUCT_SAMPLE_LIMIT}"
        )
    )
    products = [
        {
            "product_id": row.product_id,
            "product_name": row.product_name,
            "category": row.category,
            "brand": row.brand,
        }
        for row in result
    ]

    return {"tables": tables, "products": products}
