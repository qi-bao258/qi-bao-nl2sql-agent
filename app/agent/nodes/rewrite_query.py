"""
追问改写节点（多轮记忆的消费端）

checkpointer 按 thread_id 保存上一轮的 chat_history。当用户带着指代或省略
发起追问时（如上一问"统计华北的销售额"，本问"那华东呢"），本节点结合历史
把追问改写成语义完整独立的问题，写回 state["query"]，后续检索和生成链路
完全不用感知多轮。

首轮对话（chat_history 为空）直接透传原始问题，不调用 LLM，零额外成本。
"""

import yaml
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import fast_llm as llm
from app.agent.state import DataAgentState
from app.conf.app_config import app_config
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt


async def rewrite_query(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """结合对话历史把追问改写成独立完整的问题"""

    writer = runtime.stream_writer
    step = "改写问题"
    query = state["query"]
    chat_history = state.get("chat_history") or []

    # 首轮没有历史可参考，直接透传，避免无意义的 LLM 调用
    if not chat_history:
        logger.info("首轮对话，跳过问题改写")
        return {"query": query}

    writer({"type": "progress", "step": step, "status": "running"})

    try:
        # 历史用 YAML 注入提示词，与 generate_sql 节点保持一致的结构化风格
        # 只保留 role 和 content，限制轮数防止历史无限膨胀撑爆 prompt
        recent_history = chat_history[-(app_config.memory.history_max_turns * 2) :]
        prompt = PromptTemplate(
            template=load_prompt("rewrite_query"),
            input_variables=["chat_history", "query"],
        )
        chain = prompt | llm | StrOutputParser()

        rewritten = await chain.ainvoke(
            {
                "chat_history": yaml.dump(
                    recent_history, allow_unicode=True, sort_keys=False
                ),
                "query": query,
            }
        )
        rewritten = rewritten.strip() if rewritten else ""

        # 模型偶发返回空内容或超长内容时，保守回落到原始问题
        if not rewritten or len(rewritten) > 500:
            logger.warning(f"改写结果无效，回落原始问题: {rewritten[:100]}")
            rewritten = query

        logger.info(f"问题改写：{query} -> {rewritten}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"query": rewritten}

    except Exception as e:
        # 改写失败不阻断主链路：降级用原始问题继续问数，只记录告警
        logger.warning(f"问题改写失败，降级使用原始问题: {e}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"query": query}
