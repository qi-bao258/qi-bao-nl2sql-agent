"""
结果解释节点

负责把 SQL 执行结果解读成自然语言结论，作为问数链路的最后一个节点。
这一层让用户拿到的不只是裸数据表格，还有直接回答问题的结论摘要。

设计要点：
- 只喂前 explain_max_rows 行给 LLM，控制 token 成本
- 解释失败不影响已产出的查询结果：降级为跳过解释，不抛异常
- 结果为空时不调用 LLM，直接给固定话术
"""

import json

from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.conf.app_config import app_config
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt


async def explain_result(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """基于查询结果生成自然语言结论，并通过流式输出返回给前端"""

    writer = runtime.stream_writer
    step = "解读结果"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        query = state["query"]
        query_result: list = state.get("query_result") or []

        # 空结果不需要 LLM：直接给固定话术收尾
        if not query_result:
            writer({"type": "progress", "step": step, "status": "success"})
            writer(
                {
                    "type": "summary",
                    "text": "查询结果为空，当前筛选条件下没有匹配的数据。",
                }
            )
            return {}

        # 大结果集只取前 N 行做解读，控制解释阶段的 token 成本；
        # 提示词里明确要求不逐行罗列，结论不会被截断行数误导
        rows = query_result[: app_config.sql.explain_max_rows]

        prompt = PromptTemplate(
            template=load_prompt("explain_result"),
            input_variables=["query", "rows"],
        )
        chain = prompt | llm

        response = await chain.ainvoke(
            {"query": query, "rows": json.dumps(rows, ensure_ascii=False, default=str)}
        )
        summary = str(response.content).strip()

        # 解释失败或输出为空时降级：查询结果已交付，只是没有解读，不阻断链路
        if not summary:
            logger.warning("结果解释为空，跳过解读输出")
            writer({"type": "progress", "step": step, "status": "success"})
            return {}

        logger.info(f"结果解释生成成功：{summary[:80]}")
        writer({"type": "progress", "step": step, "status": "success"})
        writer({"type": "summary", "text": summary})
        return {}

    except Exception as e:
        # 解释是锦上添花：失败时降级为跳过，绝不影响已经交付的查询结果
        logger.warning(f"{step} failed（已降级跳过解读）: {e}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {}
