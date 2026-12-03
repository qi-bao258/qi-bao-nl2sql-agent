"""
ProductKnowledge 映射器

负责商品知识业务实体和 ORM 模型之间的转换，
保持项目“业务实体 -> Mapper -> ORM 模型”的统一分层风格。
"""

from dataclasses import asdict

from app.entities.product_knowledge import ProductKnowledge
from app.models.product_knowledge import ProductKnowledgeMySQL


class ProductKnowledgeMapper:
    """负责 `ProductKnowledge` 与 `ProductKnowledgeMySQL` 之间的双向转换"""

    @staticmethod
    def to_entity(model: ProductKnowledgeMySQL) -> ProductKnowledge:
        """把 ORM 模型转换回商品知识业务实体"""
        return ProductKnowledge(
            id=model.id,
            source_domain=model.source_domain,
            source_url=model.source_url,
            name=model.name,
            category=model.category,
            brand=model.brand,
            attributes=model.attributes or {},
            description=model.description or "",
            price_range=model.price_range or {},
            review_summary=model.review_summary or "",
            aliases=model.aliases or [],
            fingerprint=model.fingerprint or "",
            content_hash=model.content_hash or "",
            status=model.status or "pending",
            captured_at=model.captured_at or "",
            updated_at=model.updated_at or "",
        )

    @staticmethod
    def to_model(product_knowledge: ProductKnowledge) -> ProductKnowledgeMySQL:
        """把商品知识业务实体转换成 ORM 模型用于持久化"""
        return ProductKnowledgeMySQL(**asdict(product_knowledge))
