"""
Embedding 结果缓存

对 Embedding 客户端做一层 LRU 缓存包装：问数链路里同一关键词
（如"销售额""GMV"）在多轮请求中反复出现，重复向量化是纯浪费的
网络与推理开销。缓存按输入文本精确匹配，向量内容只由
（模型，文本）决定，知识库重建不影响其正确性。

设计思路参考 DB-GPT（MIT 协议）的查询缓存层：把确定性重复计算
挡在链路入口，失败路径不缓存（异常不写入缓存，下次照常重试）。
"""

import asyncio
from collections import OrderedDict


class CachedEmbeddingClient:
    """带 LRU 缓存的 Embedding 客户端包装器

    与被包装客户端保持鸭子类型兼容（aembed_query 签名一致），
    节点通过 runtime.context 使用时无感知。
    """

    def __init__(self, client, maxsize: int = 1024):
        self._client = client
        self._maxsize = maxsize
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        # 命中/未命中计数暴露给观测侧，验证缓存是否真的生效
        self._pending: dict[str, asyncio.Task] = {}
        self.hits = 0
        self.misses = 0

    async def aembed_query(self, text: str) -> list[float]:
        """按文本缓存向量化结果；缓存满时淘汰最久未命中的条目"""
        cached = self._cache.get(text)
        if cached is not None:
            self._cache.move_to_end(text)
            self.hits += 1
            return cached

        # 同一请求的字段和指标分支会同时查相同关键词，合并进行中的请求。
        pending = self._pending.get(text)
        if pending is None:
            pending = asyncio.create_task(self._embed(text))
            self._pending[text] = pending
            pending.add_done_callback(lambda task: self._finish(text, task))
        else:
            self.hits += 1
        return await asyncio.shield(pending)

    def _finish(self, text: str, task: asyncio.Task) -> None:
        self._pending.pop(text, None)
        if not task.cancelled():
            task.exception()  # 所有等待者取消时也回收异常

    async def _embed(self, text: str) -> list[float]:
        self.misses += 1
        vector = await self._client.aembed_query(text)
        self._cache[text] = vector
        if len(self._cache) > self._maxsize:
            self._cache.popitem(last=False)
        return vector
