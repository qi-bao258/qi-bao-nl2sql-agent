"""使用同一套本地指标口径处理咨询、召回和过滤。"""

import re

from app.conf.meta_config import load_meta_config
from app.entities.metric_info import MetricInfo


def matching_metrics(query: str) -> list[MetricInfo]:
    """按出现位置匹配，长词优先，避免将净销售额同时识别成销售额。"""
    aliases = {
        alias.casefold(): metric
        for metric in load_meta_config().metrics or []
        for alias in [metric.name, *(metric.alias or [])]
        if alias
    }
    if not aliases:
        return []
    patterns = [
        rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
        if alias.isascii()
        else re.escape(alias)
        for alias in sorted(aliases, key=len, reverse=True)
    ]
    found = {}
    for match in re.finditer("|".join(patterns), query.casefold()):
        metric = aliases[match.group()]
        found[metric.name] = MetricInfo(
            id=metric.name,
            name=metric.name,
            description=metric.description,
            relevant_columns=list(metric.relevant_columns),
            alias=list(metric.alias),
            sql_expr=metric.sql_expr,
            default_filters=list(metric.default_filters),
        )
    return list(found.values())


def requested_dimensions(query: str) -> set[str]:
    """只补充配置中存在的维度。日期 ID 和具体维度分别保留。"""
    columns = set()
    for table in load_meta_config().tables or []:
        for col in table.columns:
            if col.role != "dimension":
                continue
            if any(alias in query for alias in col.alias if len(alias) >= 2):
                columns.add(f"{table.name}.{col.name}")
    if re.search(r"20\d\d年|季度|按月|每月|各月|逐月|月份", query):
        columns.add("dim_date.year")
    if re.search(r"季度|Q[1-4]", query, re.I):
        columns.add("dim_date.quarter")
    if re.search(r"按月|每个?月|各月|逐月|月份|\d月", query):
        columns.add("dim_date.month")
    if re.search(r"退款原因|退货原因", query):
        columns.add("fact_refund.refund_reason")
    return columns


def needs_order_bridge(tables: set[str]) -> bool:
    """退款按商品、客户、地区或渠道分析时必须经过订单，不能通过日期维度连接。"""
    return "fact_refund" in tables and bool(
        tables & {"dim_product", "dim_customer", "dim_region", "dim_channel"}
    )
