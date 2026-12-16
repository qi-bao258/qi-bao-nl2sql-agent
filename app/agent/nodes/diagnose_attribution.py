"""
多步归因分析节点（Plan-and-Execute 诊断子图）

针对“为什么某指标异常/下滑/高企”类问题，执行多步拆解归因：
1. 规划：结合结构化语义配置，把归因问题拆解为 2~3 个互补维度的只读 SQL
2. 执行：逐条经过 sql_guard + EXPLAIN 校验并在角色权限连接上安全执行
3. 综合：汇总多维度统计事实，生成包含核心结论、维度拆解与经营建议的归因报告，
   同时把主维度图表与明细下发前端
"""

import json
from datetime import date

import yaml
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.nodes.explain_result import build_stats_summary, infer_chart_spec
from app.agent.nodes.validate_sql import check_refund_grain, check_region_grain
from app.agent.state import DataAgentState
from app.conf.app_config import app_config
from app.conf.meta_config import load_meta_config
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt

_MAX_STEPS = 3


def _build_schema_summary() -> tuple[str, str, str]:
    """从 meta_config.yaml 构建紧凑的表结构、指标和关联关系文本"""
    cfg = load_meta_config()
    tables_data = [
        {
            "table": t.name,
            "desc": t.description,
            "columns": [f"{c.name} ({c.description})" for c in t.columns],
        }
        for t in (cfg.tables or [])
    ]
    metrics_data = [
        {
            "name": m.name,
            "desc": m.description,
            "sql_expr": m.sql_expr,
            "columns": m.relevant_columns,
        }
        for m in (cfg.metrics or [])
    ]
    relations_data = [
        {
            "from": f"{r.from_table}.{r.from_column}",
            "to": f"{r.to_table}.{r.to_column}",
            "cardinality": r.cardinality,
            "note": r.note,
        }
        for r in (cfg.relations or [])
    ]
    return (
        yaml.dump(tables_data, allow_unicode=True, sort_keys=False),
        yaml.dump(metrics_data, allow_unicode=True, sort_keys=False),
        yaml.dump(relations_data, allow_unicode=True, sort_keys=False),
    )


async def diagnose_attribution(
    state: DataAgentState, runtime: Runtime[DataAgentContext]
):
    """执行多步拆解归因分析，产出图表、结果明细与结构化归因报告"""

    writer = runtime.stream_writer
    query = state["query"]

    plan_step = "拆解归因维度"
    exec_step = "多维度查数验证"
    synth_step = "生成归因诊断报告"

    current_step = plan_step
    writer({"type": "progress", "step": plan_step, "status": "running"})

    try:
        schema_info, metric_info, relations_info = _build_schema_summary()
        today = date.today().strftime("%Y-%m-%d")

        plan_prompt = PromptTemplate(
            template=load_prompt("plan_attribution"),
            input_variables=[
                "schema_info",
                "metric_info",
                "relations_info",
                "date_info",
                "query",
            ],
        )
        plan_chain = plan_prompt | llm | JsonOutputParser()
        raw_plan = await plan_chain.ainvoke(
            {
                "schema_info": schema_info,
                "metric_info": metric_info,
                "relations_info": relations_info,
                "date_info": today,
                "query": query,
            }
        )
        steps = [
            item
            for item in (raw_plan if isinstance(raw_plan, list) else [])
            if isinstance(item, dict) and item.get("sql")
        ][:_MAX_STEPS]

        if not steps:
            raise ValueError("未能生成有效的归因拆解计划")

        writer({"type": "progress", "step": plan_step, "status": "success"})
        current_step = exec_step
        writer({"type": "progress", "step": exec_step, "status": "running"})

        dw_repo = runtime.context["dw_mysql_repository"]
        explain_repo = runtime.context.get("explain_dw_repository") or dw_repo

        findings: list[dict] = []
        primary_result: list | None = None
        primary_sql: str | None = None

        # AsyncSession 不允许并发查询，按计划顺序安全校验并执行
        for item in steps:
            dim = str(item.get("dimension") or "维度拆解")
            purpose = str(item.get("purpose") or "")
            sql = str(item.get("sql") or "").strip().rstrip(";")
            try:
                check_region_grain(query, sql)
                check_refund_grain(sql)
                await explain_repo.validate(sql)
                rows = await dw_repo.run(sql)
                findings.append(
                    {
                        "dimension": dim,
                        "purpose": purpose,
                        "stats": build_stats_summary(rows),
                        "sample_rows": rows[:8],
                    }
                )
                if primary_result is None and rows:
                    primary_result = rows
                    primary_sql = sql
            except Exception as sub_err:
                logger.warning(f"归因拆解子查询失败 [{dim}]: {sub_err}")
                continue

        if not findings:
            writer({"type": "progress", "step": exec_step, "status": "error"})
            writer(
                {
                    "type": "error",
                    "message": "归因拆解查询均未通过校验，请尝试缩小问题范围或指定具体指标维度。",
                }
            )
            return {}

        incomplete = len(findings) < len(steps)
        writer(
            {
                "type": "progress",
                "step": exec_step,
                "status": "degraded" if incomplete else "success",
            }
        )
        if primary_result is None:
            text = (
                "各维度查询均未返回匹配数据，无法判断原因。请检查统计周期或筛选条件。"
            )
            writer({"type": "summary", "text": text})
            return {
                "chat_history": [
                    {"role": "user", "content": query},
                    {"role": "assistant", "content": text},
                ]
            }

        writer(
            {
                "type": "result",
                "data": primary_result,
                "sql": primary_sql,
                "atLimit": len(primary_result) >= app_config.sql.max_rows,
            }
        )
        chart_spec = infer_chart_spec(primary_result, query)
        if chart_spec is not None:
            writer({"type": "chart", "spec": chart_spec})

        current_step = synth_step
        writer({"type": "progress", "step": synth_step, "status": "running"})
        synth_prompt = PromptTemplate(
            template=load_prompt("synthesize_attribution"),
            input_variables=["query", "findings"],
        )
        synth_chain = synth_prompt | llm
        try:
            synth_resp = await synth_chain.ainvoke(
                {
                    "query": query,
                    "findings": json.dumps(findings, ensure_ascii=False, default=str),
                }
            )
            report = str(synth_resp.content or "").strip()
        except Exception as exc:
            logger.warning(f"归因解读降级：{type(exc).__name__}")
            report = ""
        writer(
            {
                "type": "progress",
                "step": synth_step,
                "status": "success" if report else "degraded",
            }
        )
        if not report:
            report = (
                "已返回查询结果，暂未生成可靠的归因结论。请结合对照期数据进一步核实。"
            )
        if incomplete:
            report = (
                f"已完成 {len(findings)}/{len(steps)} 个分析维度，以下结论仅基于成功返回的维度。\n"
                + report
            )

        writer({"type": "summary", "text": report})

        suggestions = [
            "按主要维度进一步拆解这个指标",
            "对比上一季度的同类指标趋势变化",
            "查看对应退款原因的详细分布情况",
        ]
        writer({"type": "suggestions", "items": suggestions})

        return {
            "sql": primary_sql or "",
            "query_result": primary_result or [],
            "chat_history": [
                {"role": "user", "content": query},
                {"role": "assistant", "content": report or "已完成多维度归因分析"},
            ],
        }

    except Exception as e:
        logger.warning(f"归因诊断流程异常: {e}")
        writer({"type": "progress", "step": current_step, "status": "error"})
        writer(
            {
                "type": "error",
                "message": "归因诊断暂时未能完成，请尝试拆分为具体指标查询（如“各渠道的退款率分别是多少”）。",
            }
        )
        return {}
