"""
`product_knowledge` ORM 模型

定义元数据库中 product_knowledge 表对应的 ORM 模型。
这张表是外部电商公开数据的真相源，Qdrant 向量集合和 ES 全文索引都可以
由它整体重建，索引损坏不算数据事故。
"""

from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.models.base import Base


class ProductKnowledgeMySQL(Base):
    """商品知识表对应的 ORM 模型"""

    __tablename__ = "product_knowledge"

    # 来源域名 + 站点商品 ID 的 sha256，跨次构建保持稳定
    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="商品知识编号"
    )
    source_domain: Mapped[str | None] = mapped_column(
        String(128), comment="来源站点域名"
    )
    source_url: Mapped[str | None] = mapped_column(String(512), comment="原始页面URL")
    name: Mapped[str | None] = mapped_column(String(256), comment="商品名称")
    category: Mapped[str | None] = mapped_column(String(128), comment="对齐后的品类")
    brand: Mapped[str | None] = mapped_column(String(128), comment="品牌")
    attributes: Mapped[dict | None] = mapped_column(JSON, comment="规格属性")
    description: Mapped[str | None] = mapped_column(Text, comment="商品描述")
    price_range: Mapped[dict | None] = mapped_column(JSON, comment="价格区间")
    review_summary: Mapped[str | None] = mapped_column(Text, comment="评价摘要")
    aliases: Mapped[list | None] = mapped_column(JSON, comment="别名列表")
    fingerprint: Mapped[str | None] = mapped_column(String(64), comment="内容指纹")
    content_hash: Mapped[str | None] = mapped_column(
        String(64),
        comment="内容变化检测哈希（清洗后稳定字段的sha256），未变化复用上次对齐",
    )
    status: Mapped[str | None] = mapped_column(
        String(16), comment="状态 pending/active/excluded"
    )
    captured_at: Mapped[str | None] = mapped_column(String(32), comment="采集时间")
    updated_at: Mapped[str | None] = mapped_column(String(32), comment="更新时间")
