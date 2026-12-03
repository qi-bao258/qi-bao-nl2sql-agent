"""
商品知识召回节点（第四路召回）

用户问题里出现商品名或俗称（如"充电宝卖得怎么样"）时，从商品知识库
定位具体商品，供 SQL 生成阶段确认商品名称与条件取值。

实现路径：关键词 + 问题语义双路召回后按商品 id 去重
- ES：商品名/别名/描述的 IK 全文匹配（精确文本命中）
- Qdrant：问题向量的语义检索（同义说法兜底，如"手机"命中具体机型）

生产化改造（与前三路召回保持一致，并发化与降级思路参考 DB-GPT 检索层设计，MIT 协议）：
- 多关键词并发检索：ES 查询按关键词并发执行
- 子任务隔离与节点级降级：单点失败丢该词结果，整体失败返回空候选不中断链路
"""

import asyncio

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState, ProductKnowledgeState
from app.core.log import logger


async def recall_product(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """召回与用户问题相关的商品知识"""

    writer = runtime.stream_writer
    step = "召回商品知识"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        keywords = state["keywords"]
        query = state["query"]
        product_es_repository = runtime.context["product_es_repository"]
        product_qdrant_repository = runtime.context["product_qdrant_repository"]
        embedding_client = runtime.context["embedding_client"]

        # 用商品 id 作为 key 自然去重：ES 和语义两路可能命中同一商品
        product_map: dict[str, ProductKnowledgeState] = {}

        # 第一路：ES 全文，按关键词并发检索，单个关键词限量控制上下文规模
        es_results = await asyncio.gather(
            *(product_es_repository.search(keyword, limit=3) for keyword in keywords),
            return_exceptions=True,
        )
        for sub_result in es_results:
            if isinstance(sub_result, BaseException):
                logger.warning(f"商品全文召回子任务失败，已跳过: {sub_result}")
                continue
            for product in sub_result:
                product_map[product.id] = product.to_prompt_payload()

        # 第二路：语义召回，用完整问题的向量兜底同义说法
        query_embedding = await embedding_client.aembed_query(query)
        semantic_products = await product_qdrant_repository.search(
            query_embedding, limit=5
        )
        for product in semantic_products:
            product_map[product.id] = product.to_prompt_payload()

        retrieved: list[ProductKnowledgeState] = list(product_map.values())
        logger.info(f"召回商品知识：{[p['name'] for p in retrieved]}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"retrieved_product_knowledges": retrieved}

    except Exception as e:
        # 降级：整体失败返回空候选，不终结问数链路
        # 商品种类问题依赖商品知识，其他问题空召回不影响主流程
        logger.warning(f"{step} 整体失败，降级为空召回: {e}")
        writer({"type": "progress", "step": step, "status": "degraded"})
        return {"retrieved_product_knowledges": []}
