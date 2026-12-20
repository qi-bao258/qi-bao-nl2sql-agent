"""
问数查询服务

负责把 API 层传入的自然语言问题转换成一次 LangGraph 工作流执行：
创建初始 State、组装 Runtime Context、消费 graph.astream 的流式输出，
并统一包装成 SSE 文本返回给路由层。

生产化改造：
- 全链路总耗时与 request_id 一起记录，便于从日志还原单次请求的性能画像
- 对外错误消息统一脱敏，内部细节只留在日志，避免向客户端暴露数据库信息
"""

import json
import time
from datetime import date

from langchain_core.embeddings import Embeddings

from app.agent.context import DataAgentContext
from app.agent.graph import get_graph
from app.agent.state import DataAgentState
from app.clients.embedding_cache import CachedEmbeddingClient
from app.core.context import request_id_ctx_var
from app.core.log import logger
from app.core.model_usage import ModelUsage
from app.core.query_cache import TurnCache, query_result_cache
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository
from app.repositories.qdrant.sql_example_qdrant_repository import (
    SQLExampleQdrantRepository,
)


class QueryService:
    """封装一次问数查询所需的业务编排逻辑"""

    def __init__(
        self,
        meta_mysql_repository: MetaMySQLRepository,
        embedding_client: Embeddings,
        dw_mysql_repository: DWMySQLRepository,
        column_qdrant_repository: ColumnQdrantRepository,
        metric_qdrant_repository: MetricQdrantRepository,
        value_es_repository: ValueESRepository,
        explain_dw_repository: DWMySQLRepository | None = None,
        sql_example_qdrant_repository: SQLExampleQdrantRepository | None = None,
        graph=None,
    ):
        # MySQL 仓储分别负责元数据补全和真实数仓环境信息读取
        self.meta_mysql_repository = meta_mysql_repository
        self.dw_mysql_repository = dw_mysql_repository
        # EXPLAIN 校验专用连接：未显式提供时与执行连接相同（admin 全量场景）
        self.explain_dw_repository = explain_dw_repository or dw_mysql_repository

        # 召回链路依赖的向量检索、Embedding 和全文检索能力由依赖层注入
        # Embedding 客户端套一层 LRU 缓存：高频关键词不再重复向量化
        self.embedding_client = CachedEmbeddingClient(embedding_client)
        self.column_qdrant_repository = column_qdrant_repository
        self.metric_qdrant_repository = metric_qdrant_repository
        self.value_es_repository = value_es_repository
        self.sql_example_qdrant_repository = sql_example_qdrant_repository
        # 编译后的 LangGraph 工作流（惰性单例，首次构造服务时编译）
        self.graph = graph if graph is not None else get_graph()

    def _build_context(self) -> DataAgentContext:
        """组装一次图执行需要的运行时上下文，SSE 流式与批量评测两条路径共用"""
        return DataAgentContext(
            column_qdrant_repository=self.column_qdrant_repository,
            embedding_client=self.embedding_client,
            metric_qdrant_repository=self.metric_qdrant_repository,
            value_es_repository=self.value_es_repository,
            meta_mysql_repository=self.meta_mysql_repository,
            dw_mysql_repository=self.dw_mysql_repository,
            explain_dw_repository=self.explain_dw_repository,
            sql_example_qdrant_repository=self.sql_example_qdrant_repository,
        )

    async def ask(
        self, query: str, thread_id: str, *, callbacks=None
    ) -> tuple[list[dict], dict]:
        """执行一次问数工作流，返回（全部进度事件, 最终 State）

        与 query() 走完全相同的图执行链路，区别在于返回形态：
        query() 面向 SSE 流式接口逐段产出，ask() 面向评测/批量调用
        一次性收集结果——最终 State 里的 sql / query_result 是评测
        对比 SQL 与结果的直接数据来源。
        """
        state = DataAgentState(query=query)
        context = self._build_context()

        events: list[dict] = []
        final_state: dict = {}
        try:
            # stream_mode 同时订阅 custom（进度事件）和 values（状态快照），
            # 最后一个 values 快照即包含最终 sql 与执行结果
            async for mode, chunk in self.graph.astream(
                input=state,
                context=context,
                config={
                    "configurable": {"thread_id": thread_id},
                    "callbacks": callbacks or [],
                },
                stream_mode=["custom", "values"],
            ):
                if mode == "custom":
                    events.append(chunk)
                elif mode == "values":
                    final_state = chunk
        except Exception as e:
            logger.exception(f"问数链路异常终止：{e}")
            events.append({"type": "error", "message": f"查询执行失败：{e}"})
        return events, final_state

    async def query(
        self,
        query: str,
        thread_id: str = "default",
        role_scope: str = "default",
        usage: ModelUsage | None = None,
    ):
        """执行一次问数工作流，并逐段产出 SSE 消息

        thread_id 决定多轮记忆的归属：同一 thread_id 的 chat_history
        由 checkpointer 跨轮延续，供追问改写节点结合历史理解指代。
        role_scope 由接口按用户名和角色生成，首轮缓存按日期隔离。
        """

        start_time = time.monotonic()

        # State 只放会被图节点读写和合并的业务数据，外部工具对象不塞进 State
        state = DataAgentState(query=query)
        # Context 保存本次图执行需要复用的外部依赖，节点通过 runtime.context 读取
        context = self._build_context()

        cache = TurnCache(scope=f"{role_scope}:{date.today().isoformat()}")
        context["turn_cache"] = cache
        usage = usage or ModelUsage()
        collected_events: list[dict] = []
        try:
            # thread_id 经 configurable 传给 checkpointer，定位并续写该会话的状态
            # stream_mode="custom" 对应节点内部 writer(...) 写出的进度消息
            async for chunk in self.graph.astream(
                input=state,
                context=context,
                config={"configurable": {"thread_id": thread_id}, "callbacks": [usage]},
                stream_mode="custom",
            ):
                collected_events.append(chunk)
                # SSE 要求每条消息以 data: 开头，并以两个换行符结束
                # ensure_ascii=False 保留中文进度文案，default=str 兜底处理日期等非 JSON 类型
                yield f"data: {json.dumps(chunk, ensure_ascii=False, default=str)}\n\n"
            if cache.key is not None:
                query_result_cache.set(
                    cache.key, collected_events, role_scope=cache.scope
                )
        except Exception as e:
            # 完整异常与堆栈留在服务端日志，配合 request_id 可以定位到具体节点
            logger.exception(f"问数链路异常终止：{e}")
            # 流式接口已经开始返回后不能再改 HTTP 状态码，因此把异常也包装成一条 SSE 消息
            # 对外只给统一话术，不透出原始报错，避免暴露数据库结构等内部信息
            # request_id 便于用户报障时快速检索对应日志
            error = {
                "type": "error",
                "message": "查询执行失败，请稍后重试或换一种问法。",
                "request_id": str(request_id_ctx_var.get()),
            }
            yield f"data: {json.dumps(error, ensure_ascii=False, default=str)}\n\n"
        finally:
            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            logger.info(
                f"问数结束 elapsed_ms={elapsed_ms} llm_calls={usage.calls} "
                f"reported_tokens={usage.tokens} calls_with_usage={usage.reported} "
                f"embedding_hits={self.embedding_client.hits} embedding_misses={self.embedding_client.misses}"
            )
