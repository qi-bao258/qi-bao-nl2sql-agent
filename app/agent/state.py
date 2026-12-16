"""
电商问数 Agent 状态定义

State 是 LangGraph 各节点之间传递和更新的共享数据
本章在用户原始问题之外，新增关键词列表和三路召回结果
并把召回到的实体整理成后续提示词更容易消费的表信息和指标信息
SQL 生成闭环会继续写入候选 SQL 以及校验错误信息，用于控制校正或执行分支
多轮记忆：chat_history 会在同一 thread_id 内跨轮累积，由 checkpointer 持久化
"""

import operator
from typing import Annotated, TypedDict

from app.entities.column_info import ColumnInfo
from app.entities.metric_info import MetricInfo
from app.entities.value_info import ValueInfo


class MetricInfoState(TypedDict, total=False):
    """面向 SQL 生成提示词的指标信息"""

    name: str
    description: str
    # 指标依赖的字段 id，用来提示模型不要脱离业务口径随意计算
    relevant_columns: list[str]
    alias: list[str]
    sql_expr: str
    default_filters: list[str]


class ColumnInfoState(TypedDict):
    """表上下文中的字段信息"""

    name: str
    type: str
    role: str
    # 字段真实样例值，尤其用于辅助 where 条件里的枚举值选择
    examples: list
    description: str
    alias: list[str]


class TableInfoState(TypedDict):
    """SQL 生成阶段真正传给模型的表结构上下文"""

    name: str
    role: str
    description: str
    columns: list[ColumnInfoState]


class DateInfoState(TypedDict):
    """SQL 生成阶段使用的当前日期上下文"""

    date: str
    weekday: str
    quarter: str


class DBInfoState(TypedDict):
    """SQL 生成阶段使用的数据库环境信息"""

    dialect: str
    version: str


class DataAgentState(TypedDict):
    """一次问数链路中的核心状态"""

    query: str  # 用户输入的查询
    cache_hit: bool
    intent: str  # 意图路由结果：query_data | meta_qa | clarify
    intent_reason: str  # 意图判定或澄清引导说明
    keywords: list[str]  # 抽取的关键词
    retrieved_column_infos: list[ColumnInfo]  # 检索到的字段信息
    retrieved_metric_infos: list[MetricInfo]  # 检索到的指标信息
    retrieved_value_infos: list[ValueInfo]  # 检索到的取值信息
    retrieved_sql_examples: list[dict]  # 检索到的标杆 Query-SQL Few-shot 示例

    table_infos: list[TableInfoState]  # 合并和补齐后的表结构上下文
    metric_infos: list[MetricInfoState]  # 合并后的指标上下文
    table_relations: list[dict]  # 候选表间的关联路径与防膨胀约束
    date_info: DateInfoState  # 当前日期 星期和季度信息
    db_info: DBInfoState  # 数据库方言和版本信息

    original_sql: str
    sql: str  # 生成或校正后的SQL

    # SQL 执行结果（行列表），供结果解释节点生成自然语言结论
    query_result: list

    error: str  # 校验SQL时出现的错误信息

    # 已执行的修正次数，用于限制 validate -> correct 循环上限，防止无限重试烧 token
    correct_count: int

    # 多轮对话历史，元素形如 {"role": "user"|"assistant", "content": str}
    # operator.add 让各节点返回的列表自动追加而不是整体覆盖
    # 同一 thread_id 的历史由 checkpointer 持久化，供追问改写使用
    chat_history: Annotated[list[dict], operator.add]
