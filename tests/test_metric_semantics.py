import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.agent.metrics import matching_metrics
from app.agent.nodes import filter_metric, filter_table, recall_metric
from app.agent.nodes.validate_sql import check_refund_grain, validate_sql
from app.conf.meta_config import load_meta_config


def cases(path):
    return [
        json.loads(line) for line in Path(path).read_text(encoding="utf8").splitlines()
    ]


@pytest.mark.parametrize(
    "query, expected",
    [
        ("退款金额率和退款率", ["退款金额率", "退款率"]),
        ("净销售额、销售额、GMV", ["净销售额", "GMV"]),
        ("退款订单数", ["退款订单数"]),
        ("客单价与平均单价", ["AOV", "件单价"]),
        ("gmv和aov", ["GMV", "AOV"]),
        ("商品编码AGMV1", []),
    ],
)
def test_metric_aliases(query, expected):
    assert [m.name for m in matching_metrics(query)] == expected


def test_metric_columns_exist():
    cfg = load_meta_config()
    columns = {f"{t.name}.{c.name}" for t in cfg.tables for c in t.columns}
    for metric in cfg.metrics:
        assert set(metric.relevant_columns) <= columns
        assert matching_metrics(metric.name)[0].name == metric.name


def test_recall_preserves_local_definitions_on_failure(monkeypatch):
    monkeypatch.setattr(recall_metric, "llm", FakeListChatModel(responses=["invalid"]))
    runtime = SimpleNamespace(
        stream_writer=lambda e: None,
        context={"embedding_client": None, "metric_qdrant_repository": None},
    )
    result = asyncio.run(
        recall_metric.recall_metric(
            {"query": "按渠道统计复购率", "keywords": []}, runtime
        )
    )
    assert [m.name for m in result["retrieved_metric_infos"]] == ["复购率"]


def test_explicit_metric_and_columns_survive_empty_model_selection(monkeypatch):
    runtime = SimpleNamespace(stream_writer=lambda e: None)
    monkeypatch.setattr(filter_table, "llm", FakeListChatModel(responses=["{}"]))
    monkeypatch.setattr(filter_metric, "llm", FakeListChatModel(responses=["[]"]))
    state = {
        "query": "净销售额是多少",
        "metric_infos": [{"name": "净销售额"}, {"name": "AOV"}],
        "table_infos": [
            {
                "name": "fact_order",
                "columns": [{"name": "order_amount"}, {"name": "order_quantity"}],
            },
            {"name": "fact_refund", "columns": [{"name": "refund_amount"}]},
        ],
    }
    result = asyncio.run(filter_table.filter_table(state, runtime))
    assert [t["columns"][0]["name"] for t in result["table_infos"]] == [
        "order_amount",
        "refund_amount",
    ]
    metrics = asyncio.run(filter_metric.filter_metric(state, runtime))
    assert metrics["metric_infos"] == [{"name": "净销售额"}]


@pytest.mark.parametrize(
    "expr",
    [
        "SUM(o.order_amount)",
        "SUM(DISTINCT order_amount)",
        "AVG(o.order_amount)",
        "SUM(o.order_quantity)",
    ],
)
def test_unsafe_join_enters_correction(expr):
    sql = f"SELECT {expr} FROM fact_order o LEFT JOIN fact_refund r ON o.order_id=r.order_id"
    runtime = SimpleNamespace(
        stream_writer=lambda e: None, context={"dw_mysql_repository": object()}
    )
    result = asyncio.run(validate_sql({"query": "净销售额", "sql": sql}, runtime))
    assert "重复统计" in result["error"]


def test_safe_queries():
    for path in [
        "evals/nl2sql_cases.jsonl",
        "evals/metric_cases.jsonl",
        "conf/sql_examples.jsonl",
    ]:
        for case in cases(path):
            check_refund_grain(case["expected_sql"])
    check_refund_grain(
        "SELECT SUM(r.refund_amount) FROM fact_order o JOIN fact_refund r USING(order_id)"
    )


def test_refund_cohorts_partial_refunds_null_buyers_and_equal_order_values():
    # 同额不同订单、一单多退、跨月退款、无客户标识及零分母。
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE fact_order(order_id TEXT, customer_id TEXT, date_id INT, order_amount REAL, order_quantity INT);
        CREATE TABLE fact_refund(order_id TEXT, refund_date_id INT, refund_amount REAL);
        INSERT INTO fact_order VALUES
          ('a','u1',20250101,100,2), ('b','u1',20250101,100,1),
          ('c','u2',20250102,80,1), ('d',NULL,20250103,20,2),
          ('e','u3',20241215,70,1);
        INSERT INTO fact_refund VALUES ('a',20250103,10),('a',20250202,20),('e',20250101,50);
    """)
    queries = {
        case["id"]: case["expected_sql"] for case in cases("evals/metric_cases.jsonl")
    }
    expected = {
        "metric_net": (270,),
        "metric_rate": (0.25,),
        "metric_amount": (0.1,),
        "metric_refund": (60,),
        "metric_repeat": (0.5,),
        "metric_price": (75, 50),
    }
    for key, values in expected.items():
        assert db.execute(queries[key]).fetchone() == pytest.approx(values)
    db.execute("DELETE FROM fact_order")
    for key in ["metric_rate", "metric_amount", "metric_repeat", "metric_price"]:
        assert all(value is None for value in db.execute(queries[key]).fetchone())
    db.close()


@pytest.mark.parametrize("names", [[], ["复购率", "件单价"]])
def test_no_redundant_metric_filter_request(monkeypatch, names):
    calls = []
    monkeypatch.setattr(filter_metric, "load_prompt", lambda *args: calls.append(args))
    runtime = SimpleNamespace(stream_writer=lambda e: None)
    state = {
        "query": "复购率和件单价是多少",
        "metric_infos": [{"name": n} for n in names],
    }
    result = asyncio.run(filter_metric.filter_metric(state, runtime))
    assert result["metric_infos"] == state["metric_infos"]
    assert not calls


def test_dated_definition_uses_metadata():
    from app.agent.nodes.route_intent import route_intent

    runtime = SimpleNamespace(stream_writer=lambda e: None)
    result = asyncio.run(
        route_intent({"query": "2025年第一季度复购率怎么算？"}, runtime)
    )
    assert result["intent"] == "meta_qa"
