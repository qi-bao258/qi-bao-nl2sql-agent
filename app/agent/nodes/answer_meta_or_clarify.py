"""
元数据口径问答与歧义澄清节点

当意图路由判定为 meta_qa（咨询表/指标口径）或 clarify（问题过于模糊）时，
直接基于结构化语义配置生成专业解答或引导话术，并推送推荐问法，避免无意义 SQL 生成。
"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.metrics import matching_metrics
from app.agent.state import DataAgentState
from app.conf.meta_config import load_meta_config
from app.core.log import logger


async def answer_meta_or_clarify(
    state: DataAgentState, runtime: Runtime[DataAgentContext]
):
    """响应元数据/口径咨询或输出歧义澄清引导"""

    writer = runtime.stream_writer
    intent = state.get("intent") or "clarify"
    query = (state.get("query") or "").strip()
    meta_cfg = load_meta_config()

    if intent == "meta_qa":
        metrics = meta_cfg.metrics or []
        tables = meta_cfg.tables or []

        # 如果问题中提到了具体指标，优先给出该指标的口径与公式
        matched_metrics = matching_metrics(query)
        if matched_metrics:
            lines = ["为您查到以下指标的业务口径与计算公式："]
            for m in matched_metrics:
                formula = f" | 公式：`{m.sql_expr}`" if m.sql_expr else ""
                lines.append(f"- **{m.name}**：{m.description}{formula}")
            text = "\n".join(lines)
        else:
            table_desc = "、".join(
                f"{t.name}（{t.description.split('，')[0]}）" for t in tables
            )
            metric_desc = "、".join(
                f"{m.name}（{m.sql_expr or m.description}）" for m in metrics
            )
            text = (
                f"当前电商数仓支持以下数据范围：\n"
                f"- **数据表**：{table_desc}\n"
                f"- **核心指标**：{metric_desc}\n"
                f"您可以直接用自然语言提问具体时间、渠道、地区或品类的经营数据。"
            )

        suggestions = [
            "统计 2025 年第一季度各大区的 GMV，并按 GMV 从高到低排序",
            "各渠道的平均订单金额（AOV）分别是多少",
            "2025 年各季度的退款金额分别是多少",
        ]
        logger.info(f"meta_qa 响应完成: query={query}")
        writer({"type": "summary", "text": text})
        writer({"type": "suggestions", "items": suggestions})
        return {
            "chat_history": [
                {"role": "user", "content": query},
                {"role": "assistant", "content": text},
            ]
        }

    # clarify 分支：主动反问并给出可点击的示例问题
    reason = (
        state.get("intent_reason")
        or "您的问题比较宽泛，暂无法确定具体的统计指标或维度。"
    )
    text = (
        f"{reason}\n"
        "建议补充**时间范围**（如 2025 年 Q1、3 月）、**核心指标**（如销售额 GMV、订单量、退款率、客单价）"
        "以及**分析维度**（如按大区、渠道、品类或商品）。您可以直接点击下方推荐问题开始查询："
    )
    suggestions = [
        "2025 年第一季度的总销售额是多少",
        "各渠道的总销售额是多少，从高到低排",
        "退款金额最高的商品是哪个",
    ]
    logger.info(f"clarify 引导响应完成: query={query}")
    writer({"type": "summary", "text": text})
    writer({"type": "suggestions", "items": suggestions})
    return {
        "chat_history": [
            {"role": "user", "content": query},
            {"role": "assistant", "content": reason},
        ]
    }
