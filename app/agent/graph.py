"""
电商问数 Agent 图编排

使用 LangGraph 把问数智能体的各个节点串成一条可观测的执行链路
当前链路已经落地关键词抽取和多路召回，字段和指标走 Qdrant 向量检索，字段取值走 ES 全文检索
整体流程先抽取用户问题关键词，再并行召回字段 字段取值和指标信息，
随后合并召回结果 过滤候选表和指标 补充额外上下文，最后生成 校验 修正并执行 SQL
"""

import asyncio
import sys

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.constants import END, START
from langgraph.graph import StateGraph
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.conf.app_config import app_config
from app.core.query_cache import query_result_cache

# Windows 默认 ProactorEventLoop 与 psycopg 异步模式不兼容，必须切换；
# 在模块导入期设置（早于任何 loop 创建），覆盖 API 服务与评测脚本两类入口
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
from app.agent.nodes.add_extra_context import add_extra_context
from app.agent.nodes.answer_meta_or_clarify import answer_meta_or_clarify
from app.agent.nodes.correct_sql import correct_sql
from app.agent.nodes.diagnose_attribution import diagnose_attribution
from app.agent.nodes.explain_result import explain_result
from app.agent.nodes.extract_keywords import extract_keywords
from app.agent.nodes.filter_metric import filter_metric
from app.agent.nodes.filter_table import filter_table
from app.agent.nodes.generate_sql import generate_sql
from app.agent.nodes.handle_failure import handle_failure
from app.agent.nodes.merge_retrieved_info import merge_retrieved_info
from app.agent.nodes.recall_column import recall_column
from app.agent.nodes.recall_metric import recall_metric
from app.agent.nodes.recall_sql_example import recall_sql_example
from app.agent.nodes.recall_value import recall_value
from app.agent.nodes.rewrite_query import rewrite_query
from app.agent.nodes.route_intent import route_intent
from app.agent.nodes.run_sql import run_sql
from app.agent.nodes.validate_sql import validate_sql
from app.agent.state import DataAgentState
from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository

# StateGraph 声明整张图使用的状态结构和运行时上下文结构
graph_builder = StateGraph(state_schema=DataAgentState, context_schema=DataAgentContext)

# 注册节点：每个节点负责问数链路中的一个清晰步骤
graph_builder.add_node("extract_keywords", extract_keywords)
graph_builder.add_node("recall_column", recall_column)
graph_builder.add_node("recall_value", recall_value)
graph_builder.add_node("recall_metric", recall_metric)
graph_builder.add_node("recall_sql_example", recall_sql_example)
graph_builder.add_node("merge_retrieved_info", merge_retrieved_info)
graph_builder.add_node("filter_metric", filter_metric)
graph_builder.add_node("filter_table", filter_table)
graph_builder.add_node("add_extra_context", add_extra_context)
graph_builder.add_node("generate_sql", generate_sql)
graph_builder.add_node("validate_sql", validate_sql)
graph_builder.add_node("correct_sql", correct_sql)
graph_builder.add_node("run_sql", run_sql)
graph_builder.add_node("handle_failure", handle_failure)
graph_builder.add_node("rewrite_query", rewrite_query)
graph_builder.add_node("route_intent", route_intent)
graph_builder.add_node("answer_meta_or_clarify", answer_meta_or_clarify)
graph_builder.add_node("diagnose_attribution", diagnose_attribution)
# 结果解释节点：把执行结果解读成自然语言结论
graph_builder.add_node("explain_result", explain_result)


def start_turn(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """每轮重置执行状态。只有无历史的首问可以读写结果缓存。"""
    update = {
        "cache_hit": False,
        "correct_count": 0,
        "sql": "",
        "error": "",
        "query_result": [],
    }
    cache = (runtime.context or {}).get("turn_cache")
    if cache is None:
        return update
    cache.key = None
    if state.get("chat_history"):
        return update
    query = state["query"]
    events = query_result_cache.get(query, role_scope=cache.scope)
    if events is None:
        cache.key = query
        return update
    result = next(event for event in events if event.get("type") == "result")
    sql = result.get("sql", "")
    rows = result.get("data", [])
    summary = next(
        (e["text"] for e in events if e.get("type") == "summary"), f"共 {len(rows)} 行"
    )
    runtime.stream_writer(
        {"type": "progress", "step": "读取缓存结果", "status": "success"}
    )
    for event in events:
        if event.get("type") != "progress":
            runtime.stream_writer(event)
    update.update(
        cache_hit=True,
        sql=sql,
        query_result=rows,
        chat_history=[
            {"role": "user", "content": query},
            {"role": "assistant", "content": f"SQL: {sql}；结果：{summary[:500]}"},
        ],
    )
    return update


graph_builder.add_node("start_turn", start_turn)
graph_builder.add_edge(START, "start_turn")
graph_builder.add_conditional_edges(
    "start_turn", lambda state: state["cache_hit"], {True: END, False: "rewrite_query"}
)
graph_builder.add_edge("rewrite_query", "route_intent")


def route_after_intent(state: DataAgentState) -> str:
    intent = state.get("intent") or "query_data"
    if intent == "diagnose":
        return "diagnose_attribution"
    if intent in ("meta_qa", "clarify"):
        return "answer_meta_or_clarify"
    return "extract_keywords"


graph_builder.add_conditional_edges(
    source="route_intent",
    path=route_after_intent,
    path_map={
        "extract_keywords": "extract_keywords",
        "answer_meta_or_clarify": "answer_meta_or_clarify",
        "diagnose_attribution": "diagnose_attribution",
    },
)
graph_builder.add_edge("answer_meta_or_clarify", END)
graph_builder.add_edge("diagnose_attribution", END)

# 关键词抽取后并行进入四类召回，分别面向字段 字段值 业务指标和标杆SQL示例
graph_builder.add_edge("extract_keywords", "recall_column")
graph_builder.add_edge("extract_keywords", "recall_value")
graph_builder.add_edge("extract_keywords", "recall_metric")
graph_builder.add_edge("extract_keywords", "recall_sql_example")

# 四路召回都完成后，再进入统一的信息合并节点
graph_builder.add_edge("recall_column", "merge_retrieved_info")
graph_builder.add_edge("recall_value", "merge_retrieved_info")
graph_builder.add_edge("recall_metric", "merge_retrieved_info")
graph_builder.add_edge("recall_sql_example", "merge_retrieved_info")

# 合并后的候选信息继续拆成表过滤和指标过滤两条线
graph_builder.add_edge("merge_retrieved_info", "filter_table")
graph_builder.add_edge("merge_retrieved_info", "filter_metric")

# 表和指标都过滤完成后，统一补充生成 SQL 所需的上下文
graph_builder.add_edge("filter_table", "add_extra_context")
graph_builder.add_edge("filter_metric", "add_extra_context")


# 空召回澄清门禁：四路召回 + 过滤后仍没有任何候选表时，
# 直接进入失败兜底给出可读话术，不再浪费 LLM 生成必然无法执行的 SQL
# （先判断知识库可答、再进入生成，参考 DB-GPT 的数据代理前置校验思路，MIT 协议）
def route_after_context(state: DataAgentState) -> str:
    if not (state.get("table_infos") or []):
        return "handle_failure"
    return "generate_sql"


graph_builder.add_conditional_edges(
    source="add_extra_context",
    path=route_after_context,
    path_map={
        "generate_sql": "generate_sql",
        "handle_failure": "handle_failure",
    },
)
graph_builder.add_edge("generate_sql", "validate_sql")


# SQL 校验通过直接执行；失败则进入修正，修正结果必须回到 validate_sql 重新校验
# 修正次数达到上限后路由进 handle_failure 兜底，保证任何失败都以结构化事件收尾
def route_after_validate(state: DataAgentState) -> str:
    if state.get("error") is None:
        return "run_sql"
    if state.get("correct_count", 0) >= app_config.sql.max_correct_attempts:
        return "handle_failure"
    return "correct_sql"


graph_builder.add_conditional_edges(
    source="validate_sql",
    path=route_after_validate,
    path_map={
        "run_sql": "run_sql",
        "correct_sql": "correct_sql",
        "handle_failure": "handle_failure",
    },
)
# 修正后的 SQL 先重新校验再决定执行或继续修正，不再直接进入 run_sql
graph_builder.add_edge("correct_sql", "validate_sql")
# 执行成功后进入结果解释节点，把数据解读成自然语言结论再收尾
graph_builder.add_edge("run_sql", "explain_result")
graph_builder.add_edge("explain_result", END)
graph_builder.add_edge("handle_failure", END)

# 多轮记忆 checkpointer：按 CHECKPOINT_DB_URL 选择持久化实现
# - 配置了 PostgreSQL 连接串：AsyncPostgresSaver，多 worker/重启后多轮上下文不丢（生产）
# - 未配置：InMemorySaver 进程内兜底，仅限本地开发（零配置启动体验）
#
# 注意：AsyncPostgresSaver 的构造函数要求运行中的事件循环（内部锁/池绑定 loop），
# 不能在模块导入期创建。因此这里只做配置校验，实际创建在两处完成：
# - lifespan 启动阶段调用 init_checkpointer()（事件循环内，含建表 setup）
# - 首次请求经 get_graph() 编译 graph 时读取已初始化的 checkpointer
checkpointer: BaseCheckpointSaver | None = None
_graph_compiled = None

if app_config.api.env == "prod" and not app_config.checkpoint.url:
    # fail-closed：生产环境不允许静默退化为内存记忆（多 worker 下必然对话错乱）
    raise RuntimeError(
        "生产环境必须配置 CHECKPOINT_DB_URL（多轮会话持久化），"
        "禁止使用进程内 InMemorySaver 上线"
    )


async def init_checkpointer() -> BaseCheckpointSaver:
    """lifespan 启动阶段初始化 checkpointer（Postgres 模式含幂等建表）"""

    global checkpointer
    if checkpointer is not None:
        return checkpointer

    if app_config.checkpoint.url:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        # 单连接方案：AsyncPostgresSaver 内部用 asyncio.Lock 串行化 checkpoint
        # 读写，小团队并发规模下足够；连接池方案在 Win+Py3.14 存在调度兼容问题
        conn = await AsyncConnection.connect(
            app_config.checkpoint.url,
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,
        )
        checkpointer = AsyncPostgresSaver(conn)
        # 幂等建 checkpoint 表（CREATE IF NOT EXISTS 语义）
        await checkpointer.setup()
    else:
        checkpointer = InMemorySaver()
    return checkpointer


def get_graph():
    """获取编译后的 graph（惰性单例）：checkpointer 就绪后才能编译"""

    global _graph_compiled, checkpointer
    if _graph_compiled is None:
        if app_config.checkpoint.url and checkpointer is None:
            raise RuntimeError(
                "checkpointer 尚未初始化：请先在 lifespan 中调用 init_checkpointer()"
            )
        if checkpointer is None:
            # 评测脚本等非 lifespan 场景的兜底：dev 无连接串时用内存实现
            checkpointer = InMemorySaver()
        _graph_compiled = graph_builder.compile(checkpointer=checkpointer)
    return _graph_compiled


# print(graph.get_graph().draw_mermaid())

if __name__ == "__main__":

    async def test():
        """本地调试关键词抽取和字段 指标 取值三路召回链路"""

        # 多路召回和上下文补全会访问 Qdrant、Embedding、ES、Meta MySQL 和 DW MySQL
        qdrant_client_manager.init()
        embedding_client_manager.init()
        es_client_manager.init()
        meta_mysql_client_manager.init()
        dw_mysql_client_manager.init()

        # Meta MySQL 用来补齐元数据，DW MySQL 用来读取数据库方言和版本
        async with (
            meta_mysql_client_manager.session_factory() as meta_session,
            dw_mysql_client_manager.session_factory() as dw_session,
        ):
            meta_mysql_repository = MetaMySQLRepository(meta_session)
            dw_mysql_repository = DWMySQLRepository(dw_session)

            # 字段和指标分别使用不同 Qdrant collection，取值检索使用 ES index
            column_qdrant_repository = ColumnQdrantRepository(
                qdrant_client_manager.client
            )
            metric_qdrant_repository = MetricQdrantRepository(
                qdrant_client_manager.client
            )
            value_es_repository = ValueESRepository(es_client_manager.client)

            # 当前只需要传入原始问题，后续节点会逐步写回召回、过滤和额外上下文结果
            state = DataAgentState(query="统计华北地区的销售总额")
            context = DataAgentContext(
                column_qdrant_repository=column_qdrant_repository,
                embedding_client=embedding_client_manager.client,
                metric_qdrant_repository=metric_qdrant_repository,
                value_es_repository=value_es_repository,
                meta_mysql_repository=meta_mysql_repository,
                dw_mysql_repository=dw_mysql_repository,
            )

            # stream_mode="custom" 会接收各节点通过 runtime.stream_writer 写出的进度信息
            async for chunk in (await get_graph()).astream(
                input=state, context=context, stream_mode="custom"
            ):
                print(chunk)

        # 关闭显式创建的异步客户端，避免本地调试时连接资源悬挂
        await qdrant_client_manager.close()
        await es_client_manager.close()
        await meta_mysql_client_manager.close()
        await dw_mysql_client_manager.close()

    asyncio.run(test())
