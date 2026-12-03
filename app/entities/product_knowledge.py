"""
商品知识实体

外部电商公开数据经清洗 对齐后落入知识库的结构化实体，
是 product_knowledge 真相源表 Qdrant collection 和 ES 索引的共同数据契约。
"""

from dataclasses import dataclass, field


@dataclass
class ProductKnowledge:
    """一条商品知识的完整表达"""

    # 来源域名 + 站点商品 ID 的 sha256，同一商品跨次构建 id 稳定，保证幂等
    id: str
    source_domain: str
    source_url: str
    name: str
    # 对齐后的品类，必须来自 dim_product.category 的真实枚举
    category: str
    brand: str
    # 规格属性，键来自采集白名单
    attributes: dict = field(default_factory=dict)
    description: str = ""
    # 价格区间 {"min": float, "max": float, "currency": "CNY", "captured_at": str}
    price_range: dict = field(default_factory=dict)
    # 评价聚合摘要，清洗脱敏后不超过 200 字
    review_summary: str = ""
    # 俗称/别名，作为 Qdrant 的独立语义入口，例如 移动电源 充电宝
    aliases: list = field(default_factory=list)
    # 规范化品牌+名称的 sha256 指纹，跨来源去重依据
    fingerprint: str = ""
    # 清洗后稳定内容字段的 sha256，增量更新依据：未变化即复用上次对齐结果
    content_hash: str = ""
    # pending: 缺关键字段；active: 对齐通过可入库；excluded: 品类无法对齐
    status: str = "pending"
    captured_at: str = ""
    updated_at: str = ""

    def to_prompt_payload(self) -> dict:
        """裁剪为进入 SQL 生成提示词的紧凑结构

        来源信息（域名 URL 指纹 时间戳）对生成 SQL 没有贡献，
        进入 prompt 前剔除，控制 token 成本。
        """

        return {
            "name": self.name,
            "category": self.category,
            "brand": self.brand,
            "attributes": self.attributes,
            "price_range": self.price_range,
            "review_summary": self.review_summary,
        }
