"""
前置意图路由节点

在进入关键词抽取和三路/四路召回之前，先识别用户意图：
- query_data: 明确的数据查询请求，进入正常 NL2SQL 链路
- meta_qa: 询问数据范围或指标口径定义，直接基于元数据作答，避免白跑召回
- clarify: 问题过于模糊缺乏核心要素，主动反问澄清并给出推荐问法
"""

import re

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import fast_llm as llm
from app.agent.state import DataAgentState
from app.conf.meta_config import load_meta_config
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt

# 强查数特征词/正则：命中时直接快速放行 query_data，零额外 LLM 延迟
_STRONG_QUERY_PATTERN = re.compile(
    r"(多少|几笔|几个|几位|最多|最少|排名|前\s*\d+|top\s*\d+|最高|最低|趋势|环比|同比|"
    r"占比|分布|汇总|合计|总计|平均|20\d{2}\s*年|\d+\s*月|Q[1-4]|第[一二三四]季度)"
)
_META_QA_PATTERN = re.compile(
    r"(你能查什么|有哪些表|有哪些指标|支持哪些|怎么算|如何计算|口径是什么|是什么意思|定义是什么)"
)
_DIAGNOSE_PATTERN = re.compile(r"(为什么|为何|原因是什么|原因分析|归因|诊断)")


async def route_intent(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """判定用户意图：query_data | diagnose | meta_qa | clarify"""

    writer = runtime.stream_writer
    step = "识别意图"
    query = (state.get("query") or "").strip()

    def decided(intent, reason):
        writer({"type": "progress", "step": step, "status": "success"})
        return {"intent": intent, "intent_reason": reason}

    # 1. 空输入直接走澄清
    if not query:
        return decided("clarify", "请输入您想查询的电商经营问题。")

    if (
        re.search(
            r"(是什么意思|定义是什么|口径是什么|怎么算|如何计算|计算公式是什么)[？?。]*$",
            query,
        )
        and "多少" not in query
    ):
        return decided("meta_qa", "咨询指标定义")

    # 2. 强归因诊断特征：先于强查数判断（避免“为什么2025年Q1退款率高”被当成普通单条查询）
    if _DIAGNOSE_PATTERN.search(query):
        logger.info(f"意图快速路由 -> diagnose: {query}")
        return decided("diagnose", "多维度归因诊断")

    # 3. 强口径/能力咨询特征：直接走 meta_qa
    if _META_QA_PATTERN.search(query) and not re.search(
        r"(20\d{2}|去年|今年|上月|昨天|多少)", query
    ):
        logger.info(f"意图快速路由 -> meta_qa: {query}")
        return decided("meta_qa", "咨询数据范围或指标口径")

    # 4. 强查数特征：直接快速放行，零额外 LLM 耗时
    if _STRONG_QUERY_PATTERN.search(query):
        return decided("query_data", "")

    writer({"type": "progress", "step": step, "status": "running"})
    try:
        meta_cfg = load_meta_config()
        table_names = [t.name for t in (meta_cfg.tables or [])]
        metric_names = [m.name for m in (meta_cfg.metrics or [])]

        prompt = PromptTemplate(
            template=load_prompt("route_intent"),
            input_variables=["table_names", "metric_names", "query"],
        )
        chain = prompt | llm | JsonOutputParser()
        result = await chain.ainvoke(
            {
                "table_names": ", ".join(table_names),
                "metric_names": ", ".join(metric_names),
                "query": query,
            }
        )
        intent = str(result.get("intent") or "query_data").strip()
        if intent not in {"query_data", "diagnose", "meta_qa", "clarify"}:
            intent = "query_data"
        reason = str(result.get("reason") or "").strip()
        logger.info(f"意图路由结果：{intent} ({reason})")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"intent": intent, "intent_reason": reason}
    except Exception as e:
        # 路由失败时降级放行正常问数链路
        logger.warning(f"{step} 降级为 query_data: {e}")
        return decided("query_data", "")
