"""
SQL 校验节点

负责在真正执行查询前，用数据库解析一次生成的 SQL
校验结果不在这里决定流程走向，而是通过 state["error"] 交给 graph.py 的条件边判断
"""

import re

import sqlglot
from langgraph.runtime import Runtime
from sqlglot import exp

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository


def check_time_grain(query: str, sql: str) -> None:
    """只拦截明确会将多年的同月或同季度合并的简单分组。"""
    if not re.search(r"(?:按|每个?|各个?|逐|分)(?:月份?|季度?)", query):
        return
    if re.search(r"历年同期|合并|不分年|忽略年份|季节性", query):
        return
    years = set(re.findall(r"(?:19|20)\d{2}", query))
    relative = set(re.findall(r"今年|去年|前年|本年|当年|上年", query))
    if len(years) + len(relative) == 1 and not re.search(r"以来|至今|起至|跨年", query):
        return
    try:
        tree = sqlglot.parse_one(sql, read="mysql")
    except sqlglot.errors.SqlglotError:
        return  # 解析失败由现有 SQL 校验处理
    if not isinstance(tree, exp.Select) or tree.find(exp.Subquery, exp.CTE):
        return
    group = tree.args.get("group")
    if not group or any(not isinstance(item, exp.Column) for item in group.expressions):
        return
    names = {item.name.lower() for item in group.expressions}
    if names & {"quarter", "month"} and "year" not in names:
        if any("year" in name or "date" in name or "年" in name for name in names):
            return
        raise ValueError(
            "跨年或未限定年份的时间序列须在 SELECT、GROUP BY 和 ORDER BY 中同时保留年份和季度或月份"
        )


def check_refund_grain(sql: str) -> None:
    """在同一 SELECT 中直接关联退款明细时，订单侧的金额和件数可能重复。"""
    if "fact_refund" not in sql.lower() or "fact_order" not in sql.lower():
        return
    try:
        tree = sqlglot.parse_one(sql, read="mysql")
    except sqlglot.errors.SqlglotError:
        return
    for select in tree.find_all(exp.Select):
        source = select.args.get("from_")
        if source is None:
            continue
        sources = [source.this, *(j.this for j in select.args.get("joins") or [])]
        tables = {
            t.name.lower(): t.alias_or_name.lower()
            for t in sources
            if isinstance(t, exp.Table)
        }
        if not {"fact_order", "fact_refund"} <= tables.keys():
            continue
        for aggregate in select.find_all(exp.Sum, exp.Avg):
            if aggregate.find_ancestor(exp.Select) is not select:
                continue
            for column in aggregate.find_all(exp.Column):
                if column.find_ancestor(exp.Select) is not select:
                    continue
                if column.name.lower() in {
                    "order_amount",
                    "order_quantity",
                } and column.table.lower() in {"", tables["fact_order"]}:
                    raise ValueError(
                        "直接关联退款明细会重复统计订单金额或件数。请先按 order_id 聚合退款再关联订单，"
                        "不得用 SUM(DISTINCT order_amount) 去重。"
                    )


def check_region_grain(query: str, sql: str) -> None:
    """region_id 为省份粒度，同一大区可以有多个 ID。"""
    if not re.search(r"(?:按|各个?|每个?|分)(?:地区|区域|大区)", query) or re.search(
        r"省|地区ID|区域ID", query, re.I
    ):
        return
    try:
        tree = sqlglot.parse_one(sql, read="mysql")
    except sqlglot.errors.SqlglotError:
        return
    if isinstance(tree, exp.Select) and tree.args.get("group"):
        grouped = {col.name.lower() for col in tree.args["group"].find_all(exp.Column)}
        if grouped & {"region_id", "province"}:
            raise ValueError(
                "大区名称对应多个省份，按地区统计应按 dim_region.region_name 分组，不要同时按 region_id 或省份分组"
            )


def check_repair_filters(query: str, original: str, repaired: str) -> None:
    """修复过程中保留用户明确点名、初始 SQL 已识别的筛选值。"""

    def filters(sql):
        tree = sqlglot.parse_one(sql, read="mysql")
        return {
            literal.this
            for where in tree.find_all(exp.Where)
            for literal in where.find_all(exp.Literal)
            if literal.is_string
        }

    try:
        before, after = filters(original), filters(repaired)
    except sqlglot.errors.SqlglotError:
        return
    for value in before:
        term = value.strip("%")
        if (
            len(term) >= 2
            and not term.isnumeric()
            and term in query
            and not any(term in other for other in after)
        ):
            raise ValueError(f"修正后丢失用户指定的筛选值『{term}』，请保留该条件")
    for year in set(re.findall(r"20\d{2}", query)):
        if year in original and year not in repaired:
            raise ValueError(f"修正后丢失用户指定的年份 {year}，请保留时间范围")


async def validate_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """校验 SQL，并返回 error 字段控制后续条件分支"""

    writer = runtime.stream_writer
    step = "校验SQL"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        # 读取 generate_sql 或 correct_sql 写入状态的候选 SQL
        sql = state["sql"]

        # SQL 可用性必须交给真实数仓判断
        # EXPLAIN 用 explain_dw_repository（admin 只读连接的全量基表）：视图与基表
        # 同名同构，校验语义等价；受限角色连接对视图 EXPLAIN 会被 MySQL 拒绝
        # （错误 1345：EXPLAIN 会穿透视图校验 invoker 的底层表权限）
        # 真正的查询执行在 run_sql 用 dw_mysql_repository 的角色连接完成
        dw_mysql_repository: DWMySQLRepository = (
            runtime.context.get("explain_dw_repository")
            or runtime.context["dw_mysql_repository"]
        )

        try:
            # validate 内部使用 explain <sql>，只关心数据库能否成功解析这条 SQL
            if state.get("correct_count") and state.get("original_sql"):
                check_repair_filters(state["query"], state["original_sql"], sql)
            check_region_grain(state.get("query", ""), sql)
            check_refund_grain(sql)
            check_time_grain(state.get("query", ""), sql)
            await dw_mysql_repository.validate(sql)
            writer({"type": "progress", "step": step, "status": "success"})
            logger.info("SQL语法正确")
            return {"error": None}
        except Exception as e:
            # 不抛出异常中断图执行，而是把错误写入状态，供条件分支进入 correct_sql；
            # 进度事件如实报 error（修正循环里下一次 validate 的 running/success 会覆盖它）
            logger.info(f"SQL语法错误：{str(e)}")
            writer({"type": "progress", "step": step, "status": "error"})
            return {"error": str(e)}

    except Exception as e:
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
