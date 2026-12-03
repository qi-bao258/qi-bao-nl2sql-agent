"""
字段取值召回节点

负责从字段值全文索引中召回候选取值
当用户问题里出现店铺名 类目名 地区名等业务值时，这一步可以帮助定位真实字段和值
实现路径和字段/指标召回不同：关键词扩展 -> Elasticsearch 全文检索 -> ValueInfo 去重

生产化改造（与字段/指标召回保持一致，并发化与降级思路参考 DB-GPT 检索层设计，MIT 协议）：
- 多关键词并发检索：ES 查询按关键词并发执行，替代逐词串行
- 子任务隔离与节点级降级：单点失败丢该词结果，整体失败返回空候选不中断链路
"""

import asyncio

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.core.log import logger
from app.entities.value_info import ValueInfo
from app.prompt.prompt_loader import load_prompt


async def recall_value(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """召回和用户问题相关的字段取值"""

    writer = runtime.stream_writer
    step = "召回字段取值"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        # query 用于让 LLM 生成字段值层面的检索词，keywords 来自上游通用关键词抽取
        query = state["query"]
        keywords = state["keywords"]
        # 字段取值更关注真实文本命中，因此这里走 Elasticsearch，而不是向量检索
        value_es_repository = runtime.context["value_es_repository"]

        # 用 LLM 把用户问法扩展成“可能出现在字段值里的词”
        # 例如“华北地区”可以补充出“华北”，避免 SQL 条件值和真实存储值不一致
        prompt = PromptTemplate(
            template=load_prompt("extend_keywords_for_value_recall"),
            input_variables=["query"],
        )
        # 字段值扩展 prompt 要求只输出 JSON 数组，解析后 result 就是 list[str]
        output_parser = JsonOutputParser()
        # LCEL 管道：填充提示词 -> 调用模型 -> 解析 JSON
        chain = prompt | llm | output_parser

        result = await chain.ainvoke({"query": query})

        # 通用关键词和字段值扩展词一起检索 ES，尽量提高真实取值召回率
        keywords = set(keywords + result)

        # 全部关键词并发检索 ES；单点失败以子任务级错误隔离
        results = await asyncio.gather(
            *(value_es_repository.search(keyword) for keyword in keywords),
            return_exceptions=True,
        )

        # 用 ValueInfo.id 去重，避免多个关键词命中同一条字段值记录
        value_infos_map: dict[str, ValueInfo] = {}
        failure_count = 0
        for sub_result in results:
            if isinstance(sub_result, BaseException):
                failure_count += 1
                logger.warning(f"取值召回子任务失败，已跳过: {sub_result}")
                continue
            for current_value_info in sub_result:
                if current_value_info.id not in value_infos_map:
                    value_infos_map[current_value_info.id] = current_value_info

        # 全部子任务失败说明检索依赖整体不可用，标记 degraded 提示结果不完整
        if results and failure_count == len(results):
            logger.warning(f"{step} 全部子任务失败，判定为检索服务降级")
            writer({"type": "progress", "step": step, "status": "degraded"})
            return {"retrieved_value_infos": []}

        # 写回 state 的是去重后的字段值实体，后续合并节点再决定如何组织上下文
        retrieved_value_infos: list[ValueInfo] = list(value_infos_map.values())
        logger.info(f"检索到字段取值：{list(value_infos_map.keys())}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"retrieved_value_infos": retrieved_value_infos}
    except Exception as e:
        # 降级：整体失败返回空候选，不终结问数链路
        logger.warning(f"{step} 整体失败，降级为空召回: {e}")
        writer({"type": "progress", "step": step, "status": "degraded"})
        return {"retrieved_value_infos": []}
