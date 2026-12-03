"""
商品知识向量仓储

管理商品向量集合。与字段/指标集合同构：
一个商品拆成 name description alias 多个语义入口向量点，
payload 挂完整实体，由 Service 层决定拆分方式。
"""

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.models import PointStruct
from qdrant_client.models import Distance, VectorParams

from app.conf.app_config import app_config
from app.entities.product_knowledge import ProductKnowledge


class ProductQdrantRepository:
    """负责商品向量集合的创建 写入和基础检索"""

    collection_name = "product_knowledge_collection"

    def __init__(self, client: AsyncQdrantClient):
        self.client = client

    async def ensure_collection(self):
        """确保商品向量集合存在，维度与全局 Embedding 配置一致"""
        if not await self.client.collection_exists(self.collection_name):
            await self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=VectorParams(
                    size=app_config.qdrant.embedding_size, distance=Distance.COSINE
                ),
            )

    async def upsert(
        self,
        ids: list,
        embeddings: list[list[float]],
        payloads: list[dict],
        batch_size: int = 10,
    ):
        """分批 upsert 商品向量点"""
        points: list[PointStruct] = [
            PointStruct(id=id, vector=embedding, payload=payload)
            for id, embedding, payload in zip(ids, embeddings, payloads)
        ]
        for i in range(0, len(points), batch_size):
            await self.client.upsert(
                collection_name=self.collection_name, points=points[i : i + batch_size]
            )

    async def delete_by_product_ids(self, product_ids: list[str]):
        """按业务 id 批量删除商品的全部语义入口向量点（下架摘除用）

        payload 里的 id 字段是稳定业务 id，用过滤器删除可以不关心
        point id 是由 (业务id, 语义文本) uuid5 派生的实现细节。
        """
        if not product_ids:
            return
        for i in range(0, len(product_ids), 100):
            batch = product_ids[i : i + 100]
            await self.client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            models.FieldCondition(
                                key="id", match=models.MatchAny(any=batch)
                            )
                        ]
                    )
                ),
            )

    async def search(
        self, embedding: list[float], score_threshold: float = 0.55, limit: int = 10
    ) -> list[ProductKnowledge]:
        """按向量相似度检索商品知识，并还原为实体

        商品名的相似度区分度低于字段名，阈值较字段召回略放宽。
        payload 是 asdict 产物，字段与实体一一对应。
        """
        result = await self.client.query_points(
            collection_name=self.collection_name,
            query=embedding,
            limit=limit,
            score_threshold=score_threshold,
        )
        return [ProductKnowledge(**point.payload) for point in result.points]
