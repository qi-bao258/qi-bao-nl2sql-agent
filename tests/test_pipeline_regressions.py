import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.agent.metrics import requested_dimensions
from app.agent.nodes import filter_table
from app.agent.nodes.explain_result import (
    build_stats_summary,
    explain_result,
    infer_chart_spec,
)
from app.agent.nodes.validate_sql import check_region_grain, check_repair_filters
from app.clients.embedding_cache import CachedEmbeddingClient
from app.core.query_cache import QueryResultCache
from app.scripts.run_eval import (
    align_presentation,
    compare_results,
    run_one_case,
    summarize_performance,
)


def test_region_grouping():
    query = "各大区的销售额从高到低排"
    with pytest.raises(ValueError, match="大区"):
        check_region_grain(
            query,
            "SELECT r.region_name FROM dim_region r GROUP BY r.region_name,r.region_id",
        )
    check_region_grain(
        query, "SELECT r.region_name FROM dim_region r GROUP BY r.region_name"
    )
    check_region_grain(
        "各省销售额", "SELECT province FROM dim_region GROUP BY province"
    )


def test_refund_bridge_and_dimensions(monkeypatch):
    query = "各季度各渠道退款金额是多少"
    assert {
        "dim_channel.channel_name",
        "dim_date.year",
        "dim_date.quarter",
    } <= requested_dimensions(query)
    runtime = SimpleNamespace(stream_writer=lambda e: None)
    monkeypatch.setattr(filter_table, "llm", FakeListChatModel(responses=["{}"]))
    tables = [
        {"name": "fact_refund", "columns": [{"name": "refund_amount"}]},
        {
            "name": "fact_order",
            "columns": [
                {"name": "order_id", "role": "primary_key"},
                {"name": "channel_id", "role": "foreign_key"},
            ],
        },
        {"name": "dim_channel", "columns": [{"name": "channel_name"}]},
    ]
    out = asyncio.run(
        filter_table.filter_table({"table_infos": tables, "query": query}, runtime)
    )
    assert [t["name"] for t in out["table_infos"]] == [
        "fact_refund",
        "fact_order",
        "dim_channel",
    ]
    assert len(out["table_infos"][1]["columns"]) == 2


@pytest.mark.parametrize("condition", ["year=2025", "region_name='华东'"])
def test_repair_preserves_explicit_conditions(condition):
    original = "SELECT x FROM t WHERE region_name='华东' AND year=2025"
    with pytest.raises(ValueError, match="丢失"):
        check_repair_filters(
            "2025年华东销售额", original, "SELECT y FROM t WHERE " + condition
        )
    check_repair_filters("2025年华东销售额", original, original.replace(" x ", " y "))


def test_collapse_pending_embeddings():
    async def run():
        calls = []

        async def embed(text):
            calls.append(text)
            await asyncio.sleep(0)
            return [0.3]

        client = CachedEmbeddingClient(SimpleNamespace(aembed_query=embed))
        vectors = await asyncio.gather(*(client.aembed_query("下单") for _ in range(4)))
        assert vectors == [[0.3]] * 4 and calls == ["下单"]
        assert client.misses == 1 and client.hits == 3

    asyncio.run(run())


def test_degraded_results_do_not_enter_cache():
    cache = QueryResultCache(enabled=True)
    cache.set(
        "按渠道分析销售额",
        [{"type": "progress", "status": "degraded"}, {"type": "result", "data": []}],
    )
    assert cache.get("按渠道分析销售额") is None


def test_chart_grain_and_precision():
    rows = [
        {"年": 2025, "季度": "Q1", "净销售额": -0.004},
        {"年": 2026, "季度": "Q1", "净销售额": 1},
    ]
    chart = infer_chart_spec(rows, "净销售额趋势")
    assert chart["chartType"] == "line" and not chart["allowPie"]
    assert chart["data"][0] == {"label": "2025 / Q1", "value": -0.004}
    rows[0]["净销售额"] = None
    assert infer_chart_spec(rows, "净销售额趋势") is None
    assert "合计" not in build_stats_summary(
        [{"年份": 2025, "退款率": 0.2}, {"年份": 2026, "退款率": 0.4}]
    )
    assert (
        "前 20 行"
        in infer_chart_spec([{"月": i, "金额": i} for i in range(24)], "趋势")["title"]
    )


@pytest.mark.parametrize("value", [None, 0, 123.45])
def test_scalar_explanation_without_model(value):
    events = []
    asyncio.run(
        explain_result(
            {"query": "销售额是多少", "query_result": [{"销售额": value}]},
            SimpleNamespace(stream_writer=events.append),
        )
    )
    text = next(e["text"] for e in events if e["type"] == "summary")
    assert ("没有可计算" in text) if value is None else (str(value) in text)


def test_comparison_consistent_column_identity():
    expected = [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
    assert not compare_results(expected, [{"x": 1, "y": 2}, {"x": 4, "y": 3}])[
        "bag_match"
    ]
    assert compare_results(expected, [{"x": 2.0, "y": 1}, {"x": 4, "y": 3.0}])[
        "bag_match"
    ]
    assert not compare_results(expected, [{"a": 2, "b": 1}, {"a": 4, "b": 3}])[
        "bag_match"
    ]


def test_period_and_rank_normalization():
    expected = [{"year_quarter": "2025Q1", "sales": 30}]
    rows, notes = align_presentation(
        expected, [{"year": 2025, "quarter": "Q1", "金额": 30}], "每季度销售额"
    )
    assert notes and compare_results(expected, rows)["bag_match"]
    expected = [{"month": 1, "sales": 30}]
    for year, match in [(2025, True), (2026, False)]:
        rows, _ = align_presentation(
            expected, [{"月份": year * 100 + 1, "金额": 30}], "2025年每月销售额"
        )
        assert compare_results(expected, rows)["bag_match"] is match
    for rank, match in [(1, True), (3, False)]:
        rows, _ = align_presentation(
            [{"x": 50}], [{"金额": 50, "排名": rank}], "销售额排名"
        )
        assert compare_results([{"x": 50}], rows)["bag_match"] is match


def test_share_precision():
    expected = [{"name": "a", "n": 1}, {"name": "b", "n": 2}]
    for rate, ok in [(0.3333, True), (0.31, False)]:
        rows = [
            {"原因": "a", "笔数": 1, "占比": rate},
            {"原因": "b", "笔数": 2, "占比": 0.6667},
        ]
        actual, _ = align_presentation(expected, rows, "退款原因分布")
        assert compare_results(expected, actual)["ordered_match"] is ok


def test_order_sensitive_status_and_error_events():
    async def run():
        case = dict(
            id="t",
            question="排序",
            tags=[],
            order_sensitive=True,
            expected_sql="SELECT 1",
        )
        events = [{"type": "result"}]

        async def ask(*args, **kwargs):
            return events, {"query_result": [{"n": 2}, {"n": 1}], "sql": "SELECT 1"}

        async def reference(*args):
            return [{"n": 1}, {"n": 2}]

        async def close():
            pass

        async def service():
            return SimpleNamespace(ask=ask), SimpleNamespace(run=reference), close

        result = await run_one_case(case, service, asyncio.Semaphore(1))
        assert result["status"] == "fail" and result["bag_match"]
        case["order_sensitive"] = False
        assert (await run_one_case(case, service, asyncio.Semaphore(1)))[
            "status"
        ] == "pass"
        events.append({"type": "error", "message": "failed"})
        assert (await run_one_case(case, service, asyncio.Semaphore(1)))[
            "status"
        ] == "error"

    asyncio.run(run())
    assert (
        summarize_performance([{"elapsed_ms": v} for v in range(1, 21)])["p95_ms"] == 19
    )


@pytest.mark.parametrize("rows", [[], [{"渠道": "线上", "金额": 50}]])
def test_attribution_empty_or_synthesis_failure_keeps_evidence(monkeypatch, rows):
    import json

    from langchain_core.runnables import RunnableLambda

    from app.agent.nodes import diagnose_attribution as node

    async def fake(prompt):
        if "多维度拆解数据" in prompt.to_string():
            raise RuntimeError("synthesis unavailable")
        return json.dumps([{"dimension": "渠道", "sql": "SELECT 1"}])

    class Repo:
        async def validate(self, sql):
            return None

        async def run(self, sql):
            return rows

    events = []
    monkeypatch.setattr(node, "llm", RunnableLambda(fake))
    runtime = SimpleNamespace(
        stream_writer=events.append, context={"dw_mysql_repository": Repo()}
    )
    state = asyncio.run(
        node.diagnose_attribution({"query": "为什么销售额下滑"}, runtime)
    )
    assert not any(e["type"] == "error" for e in events)
    assert any(e["type"] == "summary" for e in events)
    if rows:
        assert state["query_result"] == rows
        assert any(e.get("status") == "degraded" for e in events)
    else:
        assert not any(e["type"] == "result" for e in events)
        assert "无法判断" in state["chat_history"][-1]["content"]


def test_retrieval_expansion_fallback_and_skip(monkeypatch):
    from app.agent import retrieval

    query = "2025年华北销售额是多少"
    keywords = [query, "华北", "华北"]

    def broken_prompt(name):
        calls.append(name)
        raise ValueError("unavailable")

    calls = []
    monkeypatch.setattr(retrieval, "load_prompt", broken_prompt)
    assert asyncio.run(retrieval.retrieval_terms(query, keywords, "column", None)) == [
        query,
        "华北",
    ]
    assert not calls
    assert asyncio.run(
        retrieval.retrieval_terms("店铺表现", ["店铺"], "value", None)
    ) == ["店铺"]
    assert len(calls) == 1
