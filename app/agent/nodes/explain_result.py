"""
结果解释节点

负责把 SQL 执行结果解读成自然语言结论，作为问数链路的最后一个节点。
在 P1 升级中新增：
- 全量统计摘要（total_rows、数值列 sum/min/max/avg），避免大结果集只看前 N 行以偏概全
- 确定性图表推荐（chart SSE 事件：bar / line / pie），供前端直接渲染可视化
- 推荐追问引导（suggestions SSE 事件），帮助运营继续下钻分析
"""

import json
import re
from decimal import Decimal

from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.conf.app_config import app_config
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt

_TIME_KEY_RE = re.compile(
    r"^(?:(?:order_|refund_)?(?:date|month|quarter|year|day)(?:_id)?|year_month|year_quarter|(?:下单|订单|退款|销售|统计)?(?:日期|月份?|季度|年份?|年月|年季度|日|时间))$",
    re.I,
)
_NON_ADDITIVE = re.compile(
    r"率|占比|比例|均|单价|人数|买家|排名|名次|rate|ratio|avg|aov|rank|percent|share",
    re.I,
)
_ID_KEY_RE = re.compile(r"(^id$|_id$|编号|单号)", re.I)


def _to_float(val) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float, Decimal)):
        return float(val)
    return None


def build_stats_summary(query_result: list[dict]) -> str:
    """对全量查询结果计算行数与数值列聚合统计，防止 LLM 局部盲区"""

    if not query_result:
        return "总行数：0"

    total_rows = len(query_result)
    first_row = query_result[0]
    if not isinstance(first_row, dict):
        return f"总行数：{total_rows}"

    lines = [f"总行数：{total_rows}"]
    for key in first_row.keys():
        if _ID_KEY_RE.search(str(key)) or _TIME_KEY_RE.search(str(key)):
            continue
        nums = [
            num
            for row in query_result
            if isinstance(row, dict) and (num := _to_float(row.get(key))) is not None
        ]
        if not nums or len(nums) < max(1, len(query_result) // 2):
            continue
        total = sum(nums)
        avg = total / len(nums)
        if _NON_ADDITIVE.search(str(key)):
            lines.append(
                f"- {key}：最小 {min(nums):,.6g}，最大 {max(nums):,.6g}（不可直接求和）"
            )
            continue
        lines.append(
            f"- {key}：合计 {total:,.2f}，均值 {avg:,.2f}，"
            f"最小 {min(nums):,.2f}，最大 {max(nums):,.2f}"
        )
    if total_rows >= app_config.sql.max_rows:
        lines.append(
            "已达到查询行数上限，只能描述返回行，不能推断全部数据的总计、排名或占比。"
        )
    return "\n".join(lines)


def infer_chart_spec(query_result: list, query: str) -> dict | None:
    """根据结果结构与问题语义确定性地推断可视化图表规格"""

    if not isinstance(query_result, list) or len(query_result) < 2:
        return None
    if not all(isinstance(r, dict) for r in query_result[:5]):
        return None

    columns = list(query_result[0].keys())
    if len(columns) < 2:
        return None

    dimensions, metrics = [], []
    for col in columns:
        values = [row.get(col) for row in query_result if row.get(col) is not None]
        if not values or re.fullmatch(r"排名|名次|rank|ranking|序号", col, re.I):
            continue
        if (
            _TIME_KEY_RE.search(col)
            or _ID_KEY_RE.search(col)
            or not all(_to_float(v) is not None for v in values)
        ):
            dimensions.append(col)
        else:
            metrics.append(col)
    if not dimensions or not metrics:
        return None
    y_key = metrics[0]
    if any(row.get(y_key) is None for row in query_result):
        return None
    dim_col = " / ".join(dimensions)
    items = [
        {
            "label": " / ".join(
                str(row[k]) if row.get(k) is not None else "未知" for k in dimensions
            ),
            "value": float(row[y_key]),
        }
        for row in query_result[:20]
    ]
    if len({item["label"] for item in items}) != len(items):
        return None
    temporal = all(_TIME_KEY_RE.search(k) for k in dimensions)
    allow_pie = (
        not temporal
        and len(query_result) <= 8
        and not _NON_ADDITIVE.search(y_key)
        and all(item["value"] >= 0 for item in items)
        and any(item["value"] > 0 for item in items)
    )
    chart_type = "line" if temporal else "bar"
    if allow_pie and any(kw in query for kw in ("占比", "分布", "比例", "构成")):
        chart_type = "pie"
    subset = (
        f" · 前 20 行（共返回 {len(query_result)} 行）"
        if len(query_result) > 20
        else ""
    )
    return {
        "chartType": chart_type,
        "allowPie": allow_pie,
        "xKey": dim_col,
        "yKey": y_key,
        "title": f"{y_key}（按 {dim_col}）{subset}",
        "data": items,
    }


def build_followup_suggestions(query: str, query_result: list) -> list[str]:
    """根据当前问题与结果特征生成 3 条电商下钻追问建议"""

    if not query_result:
        return [
            "扩大时间范围再查一次（如 2025 年全年）",
            "各渠道的总销售额是多少，从高到低排",
            "2025 年各季度的退款金额分别是多少",
        ]

    suggestions: list[str] = []
    if "渠道" not in query:
        suggestions.append("按渠道拆解对比一下这个指标")
    if "大区" not in query and "地区" not in query:
        suggestions.append("按大区排名看看分布情况")
    if "品类" not in query:
        suggestions.append("按商品品类拆解看看哪类贡献最高")
    if "退款" not in query:
        suggestions.append("对应的退款金额和退款原因分布是怎样的")
    return suggestions[:3]


async def explain_result(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """基于查询结果生成自然语言结论、图表规格与推荐追问"""

    writer = runtime.stream_writer
    step = "解读结果"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        query = state["query"]
        query_result: list = state.get("query_result") or []

        # 空结果不需要 LLM：直接给固定话术与引导建议
        if not query_result:
            writer({"type": "progress", "step": step, "status": "success"})
            writer(
                {
                    "type": "summary",
                    "text": "查询结果为空，当前筛选条件下没有匹配的数据。",
                }
            )
            writer(
                {
                    "type": "suggestions",
                    "items": build_followup_suggestions(query, query_result),
                }
            )
            return {}

        if len(query_result) == 1 and all(v is None for v in query_result[0].values()):
            writer({"type": "progress", "step": step, "status": "success"})
            writer(
                {
                    "type": "summary",
                    "text": "当前条件下指标没有可计算的值，可能没有匹配记录或分母为零。",
                }
            )
            writer(
                {"type": "suggestions", "items": build_followup_suggestions(query, [])}
            )
            return {}

        # 单个聚合值直接展示，避免再次调用模型时改变精度或补充无依据的推断。
        if (
            len(query_result) == 1
            and len(query_result[0]) == 1
            and re.search(r"多少|几笔|总计|合计|汇总", query)
        ):
            name, value = next(iter(query_result[0].items()))
            if _to_float(value) is not None and not _ID_KEY_RE.search(str(name)):
                writer({"type": "progress", "step": step, "status": "success"})
                writer({"type": "summary", "text": f"{name}：{value}。"})
                writer(
                    {
                        "type": "suggestions",
                        "items": build_followup_suggestions(query, query_result),
                    }
                )
                return {}

        # 先下发确定性图表规格（前端可立即渲染图表，不等待 LLM 解释）
        chart_spec = infer_chart_spec(query_result, query)
        if chart_spec is not None:
            writer({"type": "chart", "spec": chart_spec})

        # 全量统计摘要 + 前 N 行样本一起喂给 LLM
        stats_summary = build_stats_summary(query_result)
        rows = query_result[: app_config.sql.explain_max_rows]

        prompt = PromptTemplate(
            template=load_prompt("explain_result"),
            input_variables=["query", "stats_summary", "rows"],
        )
        chain = prompt | llm

        response = await chain.ainvoke(
            {
                "query": query,
                "stats_summary": stats_summary,
                "rows": json.dumps(rows, ensure_ascii=False, default=str),
            }
        )
        summary = str(response.content).strip()

        writer({"type": "progress", "step": step, "status": "success"})
        if summary:
            logger.info(f"结果解释生成成功：{summary[:80]}")
            writer({"type": "summary", "text": summary})
        else:
            logger.warning("结果解释为空，跳过解读输出")

        writer(
            {
                "type": "suggestions",
                "items": build_followup_suggestions(query, query_result),
            }
        )
        return {}

    except Exception as e:
        logger.warning(f"{step} failed（已降级跳过解读）: {e}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {}
