"""
商品知识 Meta MySQL 仓储

负责 product_knowledge 真相源表的读写。
写入采用 merge 语义（MySQL 的 INSERT ... ON DUPLICATE KEY UPDATE 由
Session.merge 实现），同一商品重跑管道时覆盖旧值而不是主键冲突。
"""

from sqlalchemy import distinct, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.product_knowledge import ProductKnowledge
from app.models.product_knowledge import ProductKnowledgeMySQL
from app.repositories.mysql.meta.mappers.product_knowledge_mapper import (
    ProductKnowledgeMapper,
)


class ProductMetaRepository:
    """负责商品知识真相源的持久化与查询"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def upsert_product_knowledges(
        self, product_knowledges: list[ProductKnowledge]
    ):
        """批量 upsert 商品知识，同 id 记录覆盖更新

        merge 只在事务里排队写入，必须显式提交，
        否则脚本退出关闭 session 时全部回滚（真实环境已踩过）。
        """

        for product_knowledge in product_knowledges:
            await self.session.merge(ProductKnowledgeMapper.to_model(product_knowledge))
        await self.session.commit()

    async def get_existing_fingerprints(self) -> set[str]:
        """读取库内已有指纹，供跨次构建去重合并使用"""

        stmt = select(ProductKnowledgeMySQL.fingerprint).where(
            ProductKnowledgeMySQL.fingerprint.isnot(None),
            ProductKnowledgeMySQL.fingerprint != "",
        )
        result = await self.session.scalars(stmt)
        return set(result.all())

    async def get_active_categories(self) -> set[str]:
        """读取库内商品已对齐的品类集合，用于对齐报告"""
        stmt = select(distinct(ProductKnowledgeMySQL.category)).where(
            ProductKnowledgeMySQL.status == "active"
        )
        result = await self.session.scalars(stmt)
        return {c for c in result.all() if c}

    async def get_by_id(self, product_id: str) -> ProductKnowledge | None:
        """按 id 读取单条商品知识，不存在时返回 None"""
        model = await self.session.get(ProductKnowledgeMySQL, product_id)
        return ProductKnowledgeMapper.to_entity(model) if model else None

    async def get_by_ids(self, product_ids: list[str]) -> list[ProductKnowledge]:
        """按 id 批量读取商品知识，增量更新时比对内容哈希用"""
        if not product_ids:
            return []
        stmt = select(ProductKnowledgeMySQL).where(
            ProductKnowledgeMySQL.id.in_(product_ids)
        )
        result = await self.session.scalars(stmt)
        return [ProductKnowledgeMapper.to_entity(model) for model in result.all()]

    async def list_active_not_in(
        self, product_ids: list[str]
    ) -> list[ProductKnowledge]:
        """列出不在给定 id 集合内的 active 记录

        增量更新用：本次抓取未出现的 active 商品即候选下架对象。
        """
        stmt = select(ProductKnowledgeMySQL).where(
            ProductKnowledgeMySQL.status == "active",
            ProductKnowledgeMySQL.id.not_in(product_ids),
        )
        result = await self.session.scalars(stmt)
        return [ProductKnowledgeMapper.to_entity(model) for model in result.all()]

    async def mark_inactive(self, product_ids: list[str], updated_at: str) -> int:
        """把指定 id 的 active 记录标记为 inactive（下架），返回影响行数

        只降级 active 记录，不动 review/excluded/pending——它们本来就不在
        索引里，且 review 是人工决策队列，不能被采集行为悄悄改写。
        """
        if not product_ids:
            return 0
        stmt = (
            update(ProductKnowledgeMySQL)
            .where(
                ProductKnowledgeMySQL.id.in_(product_ids),
                ProductKnowledgeMySQL.status == "active",
            )
            .values(status="inactive", updated_at=updated_at)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount

    async def list_by_status(self, status: str) -> list[ProductKnowledge]:
        """按状态读取商品知识，人工审核入口据此列出待审清单"""
        stmt = (
            select(ProductKnowledgeMySQL)
            .where(ProductKnowledgeMySQL.status == status)
            .order_by(ProductKnowledgeMySQL.updated_at)
        )
        result = await self.session.scalars(stmt)
        return [ProductKnowledgeMapper.to_entity(model) for model in result.all()]

    async def list_all(self, limit: int = 200) -> list[ProductKnowledge]:
        """列出全部商品知识（最近更新优先），供前端只读数据总览使用"""
        stmt = (
            select(ProductKnowledgeMySQL)
            .order_by(ProductKnowledgeMySQL.updated_at.desc())
            .limit(limit)
        )
        result = await self.session.scalars(stmt)
        return [ProductKnowledgeMapper.to_entity(model) for model in result.all()]

    async def save(self, product_knowledge: ProductKnowledge):
        """保存单条商品知识（merge 语义 + 显式提交）"""
        await self.session.merge(ProductKnowledgeMapper.to_model(product_knowledge))
        await self.session.commit()
