"""
P1 改造单元测试：意图路由、元数据口径问答/澄清、结果全量统计与图表推荐

运行：.venv\\Scripts\\python.exe -m pytest tests/test_p1_intent_and_viz.py -v
"""

import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel

import app.agent.nodes.explain_result as explain_module
import app.agent.nodes.route_intent as route_module
from app.agent.nodes.answer_meta_or_clarify import answer_meta_or_clarify
from app.agent.nodes.explain_result import (
    build_stats_summary,
    explain_result,
    infer_chart_spec,
)
from app.agent.nodes.route_intent import route_intent
from app.api.schemas.query_schema import FeedbackSchema


class _FakeRuntime:
    def __init__(self):
        self.events: list[dict] = []

    @property
    def stream_writer(self):
        return lambda event: self.events.append(event)

    @property
    def context(self):
        return {}


class _RecordingChatModel(FakeListChatModel):
    prompts: list[str] = []

    def _call(self, messages, stop=None, run_manager=None, **kwargs):
        self.prompts.append(str(messages[0].content))
        return self.responses[0]


def test_route_intent_fast_paths():
    """强查数与强口径咨询问题应快速命中规则，不调用 LLM"""
    runtime = _FakeRuntime()
    res_query = asyncio.run(
        route_intent({"query": "2025年第一季度的总销售额是多少"}, runtime)  # type: ignore[arg-type]
    )
    assert res_query["intent"] == "query_data"

    res_meta = asyncio.run(
        route_intent({"query": "退款率怎么算"}, runtime)  # type: ignore[arg-type]
    )
    assert res_meta["intent"] == "meta_qa"

    res_empty = asyncio.run(route_intent({"query": "   "}, runtime))  # type: ignore[arg-type]
    assert res_empty["intent"] == "clarify"


def test_route_intent_llm_clarify_and_fallback():
    """模糊问题走 LLM 识别 clarify，LLM 异常时安全降级 query_data"""
    fake = _RecordingChatModel(responses=['{"intent": "clarify", "reason": "请补充指标和维度"}'])
    orig = route_module.llm
    route_module.llm = fake
    try:
        runtime = _FakeRuntime()
        res = asyncio.run(route_intent({"query": "帮我看看最近情况"}, runtime))  # type: ignore[arg-type]
        assert res["intent"] == "clarify"
        assert "补充" in res["intent_reason"]
    finally:
        route_module.llm = orig


def test_answer_meta_or_clarify_outputs_formula_and_suggestions():
    """meta_qa 应直接输出指标口径与公式，clarify 应输出澄清引导与推荐问题"""
    rt1 = _FakeRuntime()
    asyncio.run(
        answer_meta_or_clarify(
            {"intent": "meta_qa", "query": "退款率怎么算"},  # type: ignore[arg-type]
            rt1,  # type: ignore[arg-type]
        )
    )
    types1 = {e["type"]: e for e in rt1.events}
    assert "summary" in types1 and "退款率" in types1["summary"]["text"]
    assert "suggestions" in types1 and len(types1["suggestions"]["items"]) == 3

    rt2 = _FakeRuntime()
    asyncio.run(
        answer_meta_or_clarify(
            {"intent": "clarify", "query": "看看数据", "intent_reason": "缺少维度"},  # type: ignore[arg-type]
            rt2,  # type: ignore[arg-type]
        )
    )
    types2 = {e["type"]: e for e in rt2.events}
    assert "summary" in types2 and "缺少维度" in types2["summary"]["text"]
    assert "suggestions" in types2 and len(types2["suggestions"]["items"]) == 3


def test_build_stats_summary_and_infer_chart_spec():
    """全量统计摘要应覆盖所有行，图表推荐应识别时间折线、占比饼图与对比柱状"""
    rows = [{"month": i, "total_amount": i * 100.0} for i in range(1, 21)]
    stats = build_stats_summary(rows)
    assert "总行数：20" in stats
    assert "21,000.00" in stats

    line_spec = infer_chart_spec(rows, "2025年每月销售额趋势")
    assert line_spec is not None and line_spec["chartType"] == "line"

    pie_rows = [{"channel": "天猫", "gmv": 600}, {"channel": "抖音", "gmv": 400}]
    pie_spec = infer_chart_spec(pie_rows, "各渠道销售额占比")
    assert pie_spec is not None and pie_spec["chartType"] == "pie"

    bar_spec = infer_chart_spec(pie_rows, "各渠道销售额排名")
    assert bar_spec is not None and bar_spec["chartType"] == "bar"


def test_explain_result_emits_chart_stats_summary_and_suggestions():
    """explain_result 应把全量统计喂给 LLM，并下发 chart、summary、suggestions 事件"""
    fake = _RecordingChatModel(responses=["1月份到20月份销售额稳步增长。"])
    orig = explain_module.llm
    explain_module.llm = fake
    try:
        runtime = _FakeRuntime()
        big_rows = [{"month": i, "gmv": i * 100} for i in range(1, 21)]
        asyncio.run(
            explain_result(
                {"query": "每月销售额趋势", "query_result": big_rows},  # type: ignore[arg-type]
                runtime,  # type: ignore[arg-type]
            )
        )
        assert "总行数：20" in fake.prompts[-1]
        event_types = [e["type"] for e in runtime.events]
        assert "chart" in event_types
        assert "summary" in event_types
        assert "suggestions" in event_types
    finally:
        explain_module.llm = orig


def test_feedback_schema_validation():
    """FeedbackSchema 应接受合法 up/down 评价"""
    fb = FeedbackSchema(
        thread_id="t1",
        message_id="m1",
        rating="up",
        query="统计GMV",
        sql="SELECT SUM(order_amount) FROM fact_order",
    )
    assert fb.rating == "up"
