import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.graph import graph_builder, start_turn
from app.agent.nodes.answer_meta_or_clarify import answer_meta_or_clarify
from app.agent.nodes.recall_sql_example import _DEFAULT_EXAMPLES_PATH
from app.agent.nodes.route_intent import route_intent
from app.agent.nodes.validate_sql import check_time_grain
from app.core.query_cache import QueryResultCache, TurnCache, query_result_cache


@pytest.mark.parametrize(
    "first, second",
    [
        ("订单金额超过1.5元的有多少笔", "订单金额超过15元的有多少笔"),
        ("华东比华南多多少", "华南比华东多多少"),
        ("销售额大于100元", "销售额小于100元"),
    ],
)
def test_distinct_queries(first, second):
    cache = QueryResultCache(enabled=True, similarity_threshold=0.8)
    cache.set(first, [{"type": "result", "data": []}])
    assert cache.get(second) is None


def test_cached_first_turn_persisted_and_followup_bypasses_cache(monkeypatch):
    async def run():
        graph = graph_builder.compile(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "test"}}
        events = [{"type": "result", "sql": "SELECT 2", "data": [{"n": 2}]}]
        monkeypatch.setattr(query_result_cache, "get", lambda *a, **kw: events)
        result = [
            e
            async for e in graph.astream(
                {"query": "销售额是多少"},
                config=config,
                context={"turn_cache": TurnCache("test")},
                stream_mode="custom",
            )
        ]
        assert result[0]["step"] == "读取缓存结果"
        assert result[1:] == events
        state = (await graph.aget_state(config)).values
        assert state["chat_history"][0]["content"] == "销售额是多少"
        assert "SELECT 2" in state["chat_history"][1]["content"]
        state.update(query="按渠道拆分", correct_count=2)
        next_cache = TurnCache("test")
        update = start_turn(state, SimpleNamespace(context={"turn_cache": next_cache}))
        assert not update["cache_hit"] and next_cache.key is None
        assert update["correct_count"] == 0 and not update["query_result"]

    asyncio.run(run())


def test_clarify_keeps_question_without_examples():
    result = asyncio.run(
        answer_meta_or_clarify(
            {
                "intent": "clarify",
                "query": "看华东销售额",
                "intent_reason": "请补充时间",
            },
            SimpleNamespace(stream_writer=lambda e: None),
        )
    )
    assert [m["content"] for m in result["chat_history"]] == [
        "看华东销售额",
        "请补充时间",
    ]


@pytest.mark.parametrize(
    "query, intent",
    [
        ("销售额下滑了多少？", "query_data"),
        ("销售额为什么下滑？", "diagnose"),
        ("退款率异常是什么意思？", "meta_qa"),
    ],
)
def test_intent(query, intent):
    runtime = SimpleNamespace(stream_writer=lambda event: None)
    assert asyncio.run(route_intent({"query": query}, runtime))["intent"] == intent


def test_quarter_year():
    sql = "SELECT d.quarter, SUM(amount) FROM t d GROUP BY d.quarter"
    with pytest.raises(ValueError, match="年份"):
        check_time_grain("苹果品牌各季度的销售额分别是多少", sql)
    with pytest.raises(ValueError, match="年份"):
        check_time_grain("去年和今年各季度销售额", sql)
    check_time_grain("2025年各季度销售额", sql)
    check_time_grain("合并历年同期各季度销售额", sql)
    check_time_grain("各季度销售额", sql + ", d.year")


def test_local_examples_independent():
    def questions(path):
        return {
            json.loads(line)["question"]
            for line in path.read_text(encoding="utf8").splitlines()
        }

    examples = questions(_DEFAULT_EXAMPLES_PATH)
    assert examples and examples.isdisjoint(questions(Path("evals/nl2sql_cases.jsonl")))


def test_time_guard_accepts_reference_queries():
    for path in (_DEFAULT_EXAMPLES_PATH, Path("evals/nl2sql_cases.jsonl")):
        for line in path.read_text(encoding="utf8").splitlines():
            case = json.loads(line)
            check_time_grain(case["question"], case["expected_sql"])
