"""
P2 改造单元测试：多步归因分析子图 & 高频问数语义缓存

运行：.venv\\Scripts\\python.exe -m pytest tests/test_p2_attribution_and_cache.py -v
"""

import asyncio
import json
import time

from langchain_core.language_models.fake_chat_models import FakeListChatModel

import app.agent.nodes.diagnose_attribution as diag_module
from app.agent.nodes.diagnose_attribution import diagnose_attribution
from app.agent.nodes.route_intent import route_intent
from app.core.query_cache import QueryResultCache


class _FakeRuntime:
    def __init__(self, context: dict | None = None):
        self._context = context or {}
        self.events: list[dict] = []

    @property
    def stream_writer(self):
        return lambda event: self.events.append(event)

    @property
    def context(self):
        return self._context


class _SequentialFakeChatModel(FakeListChatModel):
    prompts: list[str] = []
    call_idx: int = 0

    def _call(self, messages, stop=None, run_manager=None, **kwargs):
        self.prompts.append(str(messages[0].content))
        idx = min(self.call_idx, len(self.responses) - 1)
        self.call_idx += 1
        return self.responses[idx]


class _FakeDWRepo:
    def __init__(self, fail_sql_substr: str | None = None):
        self.fail_sql_substr = fail_sql_substr
        self.executed: list[str] = []

    async def validate(self, sql: str):
        if self.fail_sql_substr and self.fail_sql_substr in sql:
            raise ValueError("bad sql")

    async def run(self, sql: str) -> list[dict]:
        self.executed.append(sql)
        return [
            {"channel_name": "抖音直播", "refund_amount": 52000.0},
            {"channel_name": "天猫旗舰店", "refund_amount": 18000.0},
        ]


def test_query_cache_exact_semantic_and_role_isolation():
    """缓存应支持精确/语义命中、角色隔离，并跳过指代追问与异常结果"""
    cache = QueryResultCache(
        enabled=True, ttl_seconds=60, max_size=10, similarity_threshold=0.8
    )
    events = [
        {"type": "result", "data": [{"gmv": 100}], "sql": "SELECT 100"},
        {"type": "summary", "text": "总GMV为100"},
    ]
    cache.set("2025年第一季度的总销售额是多少？", events, role_scope="admin")

    # 去标点精确命中
    assert cache.get("2025年第一季度的总销售额是多少", role_scope="admin") == events
    # 语义高相似命中
    assert cache.get("2025年第一季度总销售额是多少", role_scope="admin") == events
    # 不同角色严格隔离，analyst 不可命中 admin 缓存
    assert cache.get("2025年第一季度的总销售额是多少", role_scope="analyst") is None
    # 指代词短句不走跨会话缓存
    assert cache.get("那华东呢", role_scope="admin") is None

    # 带 error 的事件序列不缓存
    cache.set(
        "失败问题",
        [{"type": "error", "message": "failed"}],
        role_scope="admin",
    )
    assert cache.get("失败问题", role_scope="admin") is None

    # clear() 应清空所有缓存
    cache.clear()
    assert cache.get("2025年第一季度的总销售额是多少", role_scope="admin") is None


def test_query_cache_ttl_expiration():
    """超过 TTL 的缓存应自动失效"""
    cache = QueryResultCache(enabled=True, ttl_seconds=0, max_size=10)
    cache.set(
        "2025年3月订单量是多少",
        [{"type": "result", "data": [{"cnt": 10}]}],
        role_scope="admin",
    )
    time.sleep(0.02)
    assert cache.get("2025年3月订单量是多少", role_scope="admin") is None


def test_route_intent_detects_diagnose():
    """包含归因诊断语义的问题应路由到 diagnose"""
    runtime = _FakeRuntime()
    res = asyncio.run(
        route_intent({"query": "为什么2025年第一季度退款率这么高？"}, runtime)  # type: ignore[arg-type]
    )
    assert res["intent"] == "diagnose"


def test_diagnose_attribution_multi_step_and_partial_isolation():
    """归因节点应按计划执行多条拆解 SQL，隔离单条失败并输出图表与归因报告"""
    plan_json = json.dumps(
        [
            {
                "dimension": "渠道拆解",
                "purpose": "各渠道退款对比",
                "sql": "SELECT c.channel_name, SUM(r.refund_amount) AS refund_amount FROM fact_refund r JOIN fact_order f ON r.order_id = f.order_id JOIN dim_channel c ON f.channel_id = c.channel_id GROUP BY c.channel_name ORDER BY refund_amount DESC LIMIT 10",
            },
            {
                "dimension": "错误维度",
                "purpose": "模拟单条失败隔离",
                "sql": "SELECT bad_col FROM fact_refund",
            },
        ],
        ensure_ascii=False,
    )
    fake = _SequentialFakeChatModel(
        responses=[
            plan_json,
            "【核心结论】抖音直播渠道贡献了主要退款额。\n【维度拆解】抖音直播退款 5.2 万元。\n【经营建议】重点排查抖音直播品控。",
        ]
    )
    orig_llm = diag_module.llm
    diag_module.llm = fake
    dw_repo = _FakeDWRepo(fail_sql_substr="bad_col")
    try:
        runtime = _FakeRuntime(
            {"dw_mysql_repository": dw_repo, "explain_dw_repository": dw_repo}
        )
        out = asyncio.run(
            diagnose_attribution(
                {"query": "为什么2025年第一季度退款这么高"},  # type: ignore[arg-type]
                runtime,  # type: ignore[arg-type]
            )
        )
        assert len(dw_repo.executed) == 1
        event_types = [e["type"] for e in runtime.events]
        assert "result" in event_types
        assert "chart" in event_types
        assert "summary" in event_types
        assert "suggestions" in event_types
        assert "抖音直播" in out["chat_history"][1]["content"]
    finally:
        diag_module.llm = orig_llm
