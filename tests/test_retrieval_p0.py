"""
检索链路 P0 改造的单元测试

覆盖四路召回的并发化与降级、元数据批量回查、空召回澄清门禁
和 Embedding 缓存行为。LLM 用替身替换，仓储用 Fake 替换，
异步节点统一用 asyncio.run 驱动。
运行：uv run pytest tests/test_retrieval_p0.py -v
"""

import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel

import app.agent.nodes.recall_column as recall_column_module
import app.agent.nodes.recall_metric as recall_metric_module
import app.agent.nodes.recall_value as recall_value_module
from app.agent.nodes.handle_failure import handle_failure
from app.agent.nodes.recall_column import recall_column
from app.agent.nodes.recall_metric import recall_metric
from app.agent.nodes.recall_value import recall_value
from app.clients.embedding_cache import CachedEmbeddingClient
from app.entities.column_info import ColumnInfo
from app.entities.value_info import ValueInfo


class FakeRuntime:
    """最小 Runtime 替身：context 用字典承载，事件记录进列表"""

    def __init__(self, context: dict):
        self._context = context
        self.events = []

    @property
    def stream_writer(self):
        def writer(event):
            self.events.append(event)

        return writer

    @property
    def context(self):
        return self._context


class FakeChatModel(FakeListChatModel):
    """LLM 扩展词替身：固定返回 JSON 数组字符串"""

    def _call(self, messages, stop=None, run_manager=None, **kwargs):
        return self.responses[0]


def use_fake_llm(module, response: str):
    """把节点模块内的 llm 替换成固定输出的假模型，返回还原函数"""
    fake = FakeChatModel(responses=[response])
    original = module.llm
    module.llm = fake
    return lambda: setattr(module, "llm", original)


class FakeEmbedding:
    """Embedding 替身：向量化结果可断言，支持记录调用"""

    def __init__(self):
        self.calls: list[str] = []

    async def aembed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        return [float(len(text))]


class FakeColumnRepo:
    """字段向量仓储替身：按关键词返回候选，可对特定关键词抛错"""

    def __init__(self, results: dict[str, list[ColumnInfo]], fail_on: set | None = None):
        self.results = results
        self.fail_on = fail_on or set()

    async def search(self, embedding: list[float], **kwargs) -> list[ColumnInfo]:
        # FakeEmbedding 的向量是 [len(text)]，能反查回关键词
        keyword_len = int(embedding[0])
        keyword = next(
            (k for k in self.results if len(k) == keyword_len), "unknown"
        )
        if keyword in self.fail_on:
            raise RuntimeError("qdrant down")
        return self.results.get(keyword, [])


class BrokenRepo:
    """整体故障的仓储替身：search 恒抛异常"""

    async def search(self, embedding, **kwargs):
        raise RuntimeError("service unavailable")


class BrokenEmbedding:
    """Embedding 服务故障替身：向量化恒抛异常，触发节点级降级"""

    async def aembed_query(self, text):
        raise RuntimeError("embedding service down")


def make_column(id: str) -> ColumnInfo:
    return ColumnInfo(
        id=id,
        name=id.split(".")[-1],
        type="VARCHAR",
        role="dimension",
        examples=[],
        description="测试字段",
        alias=[],
        table_id="t1",
    )


# ===== 字段召回：并发 + 去重 + 降级 =====


def test_recall_column_concurrent_dedup():
    """多关键词并发召回结果按字段 id 去重合并"""

    restore = use_fake_llm(recall_column_module, '["扩展词ab"]')
    try:
        col_a = make_column("dim_region.region_name")
        col_b = make_column("dw_sales.amount")
        embedding = FakeEmbedding()
        repo = FakeColumnRepo(
            results={"销售额": [col_a], "扩展词ab": [col_a, col_b]}
        )
        runtime = FakeRuntime(
            {"embedding_client": embedding, "column_qdrant_repository": repo}
        )
        state = {"keywords": ["销售额"], "query": "统计销售额"}

        result = asyncio.run(recall_column(state, runtime))  # type: ignore[arg-type]

        # 两个关键词都被向量化（含 LLM 扩展词）
        assert set(embedding.calls) == {"销售额", "扩展词ab"}
        # col_a 被两个关键词命中，只保留一份
        ids = [c.id for c in result["retrieved_column_infos"]]
        assert sorted(ids) == ["dim_region.region_name", "dw_sales.amount"]
    finally:
        restore()


def test_recall_column_single_keyword_failure_is_isolated():
    """单个关键词召回失败只丢该词结果，其余关键词正常返回"""

    restore = use_fake_llm(recall_column_module, '["扩展词ab"]')
    try:
        col_a = make_column("dim_region.region_name")
        # "扩展词ab"（长度 5）对应的子任务抛错
        repo = FakeColumnRepo(
            results={"销售额": [col_a], "扩展词ab": []}, fail_on={"扩展词ab"}
        )
        embedding = FakeEmbedding()
        runtime = FakeRuntime(
            {"embedding_client": embedding, "column_qdrant_repository": repo}
        )
        state = {"keywords": ["销售额"], "query": "q"}

        result = asyncio.run(recall_column(state, runtime))  # type: ignore[arg-type]

        ids = [c.id for c in result["retrieved_column_infos"]]
        assert ids == ["dim_region.region_name"]
        # 主步骤仍报 success：链路不因单点失败中断
        statuses = [(e["step"], e["status"]) for e in runtime.events]
        assert ("召回字段信息", "success") in statuses
    finally:
        restore()


def test_recall_column_all_keyword_failures_mark_degraded():
    """全部关键词召回失败说明检索依赖整体不可用：返回空候选 + degraded"""

    restore = use_fake_llm(recall_column_module, '["x"]')
    try:
        runtime = FakeRuntime(
            {"embedding_client": FakeEmbedding(), "column_qdrant_repository": BrokenRepo()}
        )
        state = {"keywords": ["销售额"], "query": "q"}

        result = asyncio.run(recall_column(state, runtime))  # type: ignore[arg-type]

        assert result == {"retrieved_column_infos": []}
        statuses = [(e["step"], e["status"]) for e in runtime.events]
        assert ("召回字段信息", "degraded") in statuses
    finally:
        restore()


def test_recall_column_embedding_failure_degrades_to_empty():
    """Embedding 服务故障时节点级降级返回空候选并标记 degraded"""

    restore = use_fake_llm(recall_column_module, '["x"]')
    try:
        runtime = FakeRuntime(
            {"embedding_client": BrokenEmbedding(), "column_qdrant_repository": FakeColumnRepo(results={})}
        )
        state = {"keywords": ["销售额"], "query": "q"}

        result = asyncio.run(recall_column(state, runtime))  # type: ignore[arg-type]

        assert result == {"retrieved_column_infos": []}
        statuses = [(e["step"], e["status"]) for e in runtime.events]
        assert ("召回字段信息", "degraded") in statuses
    finally:
        restore()


# ===== 指标 / 取值召回：降级 =====


def test_recall_metric_repo_failure_marks_degraded():
    """指标仓储整体故障：返回空候选 + degraded，链路不断"""

    restore = use_fake_llm(recall_metric_module, '["x"]')
    try:
        runtime = FakeRuntime(
            {"embedding_client": FakeEmbedding(), "metric_qdrant_repository": BrokenRepo()}
        )
        state = {"keywords": ["销售额"], "query": "q"}

        result = asyncio.run(recall_metric(state, runtime))  # type: ignore[arg-type]

        assert result == {"retrieved_metric_infos": []}
        statuses = [(e["step"], e["status"]) for e in runtime.events]
        assert ("召回指标信息", "degraded") in statuses
    finally:
        restore()


def test_recall_metric_embedding_failure_degrades_to_empty():
    """Embedding 服务故障时节点级降级返回空候选并标记 degraded"""

    restore = use_fake_llm(recall_metric_module, '["x"]')
    try:
        runtime = FakeRuntime(
            {"embedding_client": BrokenEmbedding(), "metric_qdrant_repository": BrokenRepo()}
        )
        state = {"keywords": ["销售额"], "query": "q"}

        result = asyncio.run(recall_metric(state, runtime))  # type: ignore[arg-type]

        assert result == {"retrieved_metric_infos": []}
        statuses = [(e["step"], e["status"]) for e in runtime.events]
        assert ("召回指标信息", "degraded") in statuses
    finally:
        restore()


def test_recall_value_dedup_and_repo_failure_isolation():
    """取值召回：正常路径去重合并；仓储故障返回空候选 + success"""

    restore = use_fake_llm(recall_value_module, '["华北"]')
    try:
        class FakeValueRepo:
            def __init__(self, broken=False):
                self.broken = broken

            async def search(self, keyword, **kwargs):
                if self.broken:
                    raise RuntimeError("es down")
                if keyword == "华北":
                    return [
                        ValueInfo(id="v1", value="华北", column_id="dim_region.region_name")
                    ]
                return []

        runtime = FakeRuntime({"value_es_repository": FakeValueRepo()})
        state = {"keywords": ["华北"], "query": "华北销量"}
        result = asyncio.run(recall_value(state, runtime))  # type: ignore[arg-type]
        assert [v.id for v in result["retrieved_value_infos"]] == ["v1"]

        broken_runtime = FakeRuntime({"value_es_repository": FakeValueRepo(broken=True)})
        degraded = asyncio.run(recall_value(state, broken_runtime))  # type: ignore[arg-type]
        assert degraded == {"retrieved_value_infos": []}
        statuses = [(e["step"], e["status"]) for e in broken_runtime.events]
        assert ("召回字段取值", "degraded") in statuses
    finally:
        restore()


# ===== 空召回澄清门禁 =====


def test_handle_failure_empty_table_gate_message():
    """无候选表进兜底时给澄清话术，而不是 SQL 修正失败话术"""

    class _Runtime:
        def __init__(self):
            self.events = []

        @property
        def stream_writer(self):
            return lambda e: self.events.append(e)

        @property
        def context(self):
            return {}

    runtime = _Runtime()
    state = {"query": "随便说点什么", "table_infos": [], "error": None}

    asyncio.run(handle_failure(state, runtime))  # type: ignore[arg-type]

    errors = [e for e in runtime.events if e["type"] == "error"]
    assert len(errors) == 1
    assert "未能从知识库中找到与问题相关的数据表" in errors[0]["message"]
    # 不应出现"修正"字样：问题还没走到 SQL 生成阶段
    assert "修正" not in errors[0]["message"]


def test_handle_failure_sql_error_keeps_original_message():
    """正常校验失败路径不受门禁影响：table_infos 非空时保持原话术"""

    class _Runtime:
        def __init__(self):
            self.events = []

        @property
        def stream_writer(self):
            return lambda e: self.events.append(e)

        @property
        def context(self):
            return {}

    runtime = _Runtime()
    state = {
        "query": "统计销售额",
        "table_infos": [{"name": "dw_sales"}],
        "error": "syntax error near from",
        "correct_count": 2,
    }

    asyncio.run(handle_failure(state, runtime))  # type: ignore[arg-type]

    errors = [e for e in runtime.events if e["type"] == "error"]
    assert "修正" in errors[0]["message"]


# ===== Embedding 缓存 =====


def test_embedding_cache_hit_and_eviction():
    """相同文本命中缓存不重复调用底层客户端；超限淘汰最久未命中"""

    class CountingEmbedding:
        def __init__(self):
            self.calls = 0

        async def aembed_query(self, text):
            self.calls += 1
            return [float(len(text))]

    inner = CountingEmbedding()
    client = CachedEmbeddingClient(inner, maxsize=2)

    async def drive():
        await client.aembed_query("销售额")   # miss -> 调用1
        await client.aembed_query("销售额")   # hit
        await client.aembed_query("GMV")      # miss -> 调用2
        await client.aembed_query("销售额")   # hit，"销售额"移到队尾
        await client.aembed_query("转化率")   # miss -> 调用3，缓存满(3>2)淘汰最旧 "GMV"
        await client.aembed_query("GMV")      # 已被淘汰 -> miss -> 调用4

    asyncio.run(drive())

    assert inner.calls == 4  # 销售额/GMV/转化率/GMV(被淘汰后重查)
    assert client.hits == 2
    assert client.misses == 4
    assert len(client._cache) == 2  # maxsize=2
