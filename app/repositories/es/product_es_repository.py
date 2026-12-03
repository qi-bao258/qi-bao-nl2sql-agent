"""
商品知识 ES 全文仓储

商品名称 别名 描述走 IK 分词全文检索，用于第四路召回：
用户问题里出现商品名或俗称时，定位到具体商品知识。
品类和品牌是 keyword，供过滤和聚合使用。
"""

from dataclasses import asdict

from elasticsearch import AsyncElasticsearch

from app.entities.product_knowledge import ProductKnowledge


class ProductESRepository:
    """负责商品全文索引的创建 写入和基础检索"""

    index_name = "product_knowledge_index"

    index_mappings = {
        "dynamic": False,
        "properties": {
            "id": {"type": "keyword"},
            "name": {
                "type": "text",
                "analyzer": "ik_max_word",
                "search_analyzer": "ik_max_word",
            },
            "aliases": {
                "type": "text",
                "analyzer": "ik_max_word",
                "search_analyzer": "ik_max_word",
            },
            "description": {
                "type": "text",
                "analyzer": "ik_max_word",
                "search_analyzer": "ik_max_word",
            },
            # keyword 字段用于精确过滤与展示，不参与全文召回
            "category": {"type": "keyword"},
            "brand": {"type": "keyword"},
            "status": {"type": "keyword"},
        },
    }

    def __init__(self, client: AsyncElasticsearch):
        self.client = client

    async def ensure_index(self):
        """确保商品索引已创建"""
        if not await self.client.indices.exists(index=self.index_name):
            await self.client.indices.create(
                index=self.index_name, mappings=self.index_mappings
            )

    async def index(self, product_knowledges: list[ProductKnowledge], batch_size=20):
        """分批写入商品知识，稳定 id 保证重跑幂等"""
        if not product_knowledges:
            return

        for i in range(0, len(product_knowledges), batch_size):
            batch = product_knowledges[i : i + batch_size]
            operations = []
            for product in batch:
                operations.append(
                    {"index": {"_index": self.index_name, "_id": product.id}}
                )
                operations.append(asdict(product))
            await self.client.bulk(operations=operations)

    async def delete_by_ids(self, product_ids: list[str]):
        """按业务 id 批量删除商品文档（下架摘除用）

        bulk delete 对不存在的文档返回 not_found 而不报错，天然幂等。
        """
        if not product_ids:
            return
        operations = [
            {"delete": {"_index": self.index_name, "_id": pid}} for pid in product_ids
        ]
        await self.client.bulk(operations=operations)

    async def search(
        self, keyword: str, limit: int = 5, score_threshold: float = 1.0
    ) -> list[ProductKnowledge]:
        """按关键词全文检索商品，只返回已对齐生效的记录

        名称和别名权重最高（最常出现在用户问题里），描述兜底；
        status=active 过滤保证 excluded/pending 记录不进问数上下文。
        """
        resp = await self.client.search(
            index=self.index_name,
            query={
                "bool": {
                    "must": [
                        {
                            "multi_match": {
                                "query": keyword,
                                "fields": ["name^3", "aliases^2", "description"],
                            }
                        }
                    ],
                    "filter": [{"term": {"status": "active"}}],
                }
            },
            size=limit,
            min_score=score_threshold,
        )
        return [ProductKnowledge(**hit["_source"]) for hit in resp["hits"]["hits"]]
