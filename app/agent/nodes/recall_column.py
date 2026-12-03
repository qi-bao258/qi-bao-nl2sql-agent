"""
字段召回节点

负责根据关键词从字段向量知识库中召回候选字段
它解决的是“用户问题可能对应哪些数据库字段”的问题
主线是：关键词扩展 -> Embedding -> Qdrant 相似度检索 -> ColumnInfo 去重

生产化改造（并发化与降级思路参考 DB-GPT 检索层设计，MIT 协议）：
- 多关键词并发召回：Embedding 与向量检索按关键词并发执行，替代逐词串行
- 子任务隔离：单个关键词召回失败只丢该词的结果，其余关键词正常生效
- 节点级降级：检索服务整体异常时返回空候选并留痕，不中断问数链路
"""

import asyncio

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.core.log import logger
from app.entities.column_info import ColumnInfo
from app.prompt.prompt_loader import load_prompt


async def recall_column(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """召回和用户问题语义相关的字段元数据"""

    writer = runtime.stream_writer
    step = "召回字段信息"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        # state 保存图内业务中间结果：原始问题和上游抽取出的关键词
        keywords = state["keywords"]
        query = state["query"]
        # context 保存外部运行时工具：向量仓储和 Embedding 客户端
        column_qdrant_repository = runtime.context["column_qdrant_repository"]
        embedding_client = runtime.context["embedding_client"]

        # 用 LLM 把用户问法扩展成“字段语义”列表，例如“销售总额”可扩展出“销售金额”
        prompt = PromptTemplate(
            template=load_prompt("extend_keywords_for_column_recall"),
            input_variables=["query"],
        )
        # 提示词要求模型只输出 JSON 数组，解析后 result 就是 list[str]
        output_parser = JsonOutputParser()
        # LCEL 管道：填充提示词 -> 调用模型 -> 解析 JSON
        chain = prompt | llm | output_parser

        result = await chain.ainvoke({"query": query})

        # 原始关键词和 LLM 扩展词一起参与召回；set 去重，避免重复请求同一关键词
        keywords = set(keywords + result)

        async def _embed_and_search(keyword: str) -> list[ColumnInfo]:
            """单关键词的完整召回子任务：向量化后立刻查一次向量库"""
            embedding = await embedding_client.aembed_query(keyword)
            return await column_qdrant_repository.search(embedding)

        # 全部关键词并发召回；return_exceptions=True 把单点失败变成子任务级错误
        results = await asyncio.gather(
            *(_embed_and_search(keyword) for keyword in keywords),
            return_exceptions=True,
        )

        # 用字段 id 做唯一键，因为多个关键词、同一字段的多个向量点都可能命中同一个字段
        column_info_map: dict[str, ColumnInfo] = {}
        failure_count = 0
        for sub_result in results:
            if isinstance(sub_result, BaseException):
                # 单个关键词失败只影响该词的召回，留痕后继续消费其余结果
                failure_count += 1
                logger.warning(f"字段召回子任务失败，已跳过: {sub_result}")
                continue
            for column_info in sub_result:
                if column_info.id not in column_info_map:
                    column_info_map[column_info.id] = column_info

        # 全部子任务失败说明检索依赖整体不可用，标记 degraded 提示结果不完整
        if results and failure_count == len(results):
            logger.warning(f"{step} 全部子任务失败，判定为检索服务降级")
            writer({"type": "progress", "step": step, "status": "degraded"})
            return {"retrieved_column_infos": []}

        # 写回 state 的是去重后的 ColumnInfo 列表，不暴露 Qdrant 原始 point 结构
        retrieved_column_infos: list[ColumnInfo] = list(column_info_map.values())

        writer({"type": "progress", "step": step, "status": "success"})
        return {"retrieved_column_infos": retrieved_column_infos}
    except Exception as e:
        # 降级：召回依赖的检索服务故障时返回空候选，链路继续由下游节点兜底，
        # 避免一路召回异常直接终结整条问数流程
        logger.warning(f"{step} 整体失败，降级为空召回: {e}")
        writer({"type": "progress", "step": step, "status": "degraded"})
        return {"retrieved_column_infos": []}
