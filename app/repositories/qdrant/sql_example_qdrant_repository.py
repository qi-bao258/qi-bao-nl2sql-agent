"""
标杆 Query-SQL 向量仓储

管理 sql_example_collection 集合，支持将历史高准确率问答对向量化入库与语义召回。
"""

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from app.conf.app_config import app_config
from app.entities.sql_example import SQLExample


class SQLExampleQdrantRepository:
    """负责标杆 Query-SQL 向量集合的创建、写入与检索"""

    collection_name = "sql_example_collection"

    def __init__(self, client: AsyncQdrantClient):
        from app.clients.lite_embeddings import collection
        self.collection_name=collection(self.collection_name)
        self.client = client

    async def ensure_collection(self):
        """确保标杆示例向量集合存在，并按当前 Embedding 维度初始化"""
        if not await self.client.collection_exists(self.collection_name):
            await self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=VectorParams(
                    size=app_config.qdrant.embedding_size,
                    distance=Distance.COSINE,
                ),
            )

    async def upsert(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        payloads: list[dict],
        batch_size: int = 20,
    ):
        """分批写入标杆 Query-SQL 向量点"""
        points: list[PointStruct] = [
            PointStruct(id=id, vector=embedding, payload=payload)
            for id, embedding, payload in zip(ids, embeddings, payloads)
        ]
        for i in range(0, len(points), batch_size):
            await self.client.upsert(
                collection_name=self.collection_name, points=points[i : i + batch_size]
            )

    async def search(
        self, embedding: list[float], score_threshold: float = 0.6, limit: int = 3
    ) -> list[SQLExample]:
        """按向量相似度检索最相近的标杆 Query-SQL 示例"""
        if not await self.client.collection_exists(self.collection_name):
            return []
        result = await self.client.query_points(
            collection_name=self.collection_name,
            query=embedding,
            limit=limit,
            score_threshold=score_threshold,
        )
        return [SQLExample(**point.payload) for point in result.points]
