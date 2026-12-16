"""
P0 改造单元测试：结构化语义层防线 & Query-SQL Few-shot 召回

覆盖：
1. meta_config.yaml 中指标公式（sql_expr）、AOV 依赖字段修复与表关联关系（relations）加载
2. merge_retrieved_info 自动补齐指标的 sql_expr，add_extra_context 注入相关表的 table_relations
3. recall_sql_example 优先走 Qdrant 向量召回，无 Qdrant 集合时降级本地词法相似度召回（且过滤自身问题防泄漏）
4. generate_sql 把 table_relations 与 retrieved_sql_examples 注入 Prompt
"""

import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel

import app.agent.nodes.generate_sql as generate_sql_module
from app.agent.nodes.add_extra_context import add_extra_context
from app.agent.nodes.generate_sql import generate_sql
from app.agent.nodes.merge_retrieved_info import merge_retrieved_info
from app.agent.nodes.recall_sql_example import (
    recall_sql_example,
    search_local_sql_examples,
)
from app.conf.meta_config import load_meta_config
from app.entities.column_info import ColumnInfo
from app.entities.metric_info import MetricInfo
from app.entities.sql_example import SQLExample
from app.entities.table_info import TableInfo


class _FakeRuntime:
    def __init__(self, context: dict):
        self._context = context
        self.events: list[dict] = []

    @property
    def stream_writer(self):
        return lambda event: self.events.append(event)

    @property
    def context(self):
        return self._context


class _FakeMetaRepo:
    async def get_column_infos_by_ids(self, ids: list[str]) -> dict[str, ColumnInfo]:
        return {
            cid: ColumnInfo(
                id=cid,
                name=cid.split(".")[-1],
                type="decimal(10,2)",
                role="measure",
                examples=[],
                description="desc",
                alias=[],
                table_id=cid.split(".")[0],
            )
            for cid in ids
        }

    async def get_key_columns_by_table_ids(self, table_ids: list[str]) -> dict:
        return {}

    async def get_table_infos_by_ids(
        self, table_ids: list[str]
    ) -> dict[str, TableInfo]:
        return {
            tid: TableInfo(id=tid, name=tid, role="fact", description="表")
            for tid in table_ids
        }


class _FakeDWRepo:
    async def get_db_info(self) -> dict:
        return {"dialect": "mysql", "version": "8.0"}


class _FakeEmbedding:
    async def aembed_query(self, text: str) -> list[float]:
        return [0.1, 0.2]


class _FakeSQLExampleRepo:
    def __init__(self, hits: list[SQLExample]):
        self._hits = hits

    async def search(self, embedding: list[float], limit: int = 3) -> list[SQLExample]:
        return self._hits[:limit]


class _RecordingChatModel(FakeListChatModel):
    prompts: list[str] = []

    def _call(self, messages, stop=None, run_manager=None, **kwargs):
        self.prompts.append(str(messages[0].content))
        return self.responses[0]


def test_meta_config_has_aov_columns_and_relations():
    """meta_config.yaml 应包含修正后的 AOV 依赖字段、公式与防膨胀表关系"""
    cfg = load_meta_config()
    metrics = {m.name: m for m in (cfg.metrics or [])}
    assert "GMV" in metrics and metrics["GMV"].sql_expr
    assert "AOV" in metrics
    assert "fact_order.order_amount" in metrics["AOV"].relevant_columns
    assert "fact_order.order_id" in metrics["AOV"].relevant_columns
    assert metrics["AOV"].sql_expr

    rels = cfg.relations or []
    refund_to_order = [
        r for r in rels if r.from_table == "fact_refund" and r.to_table == "fact_order"
    ]
    assert len(refund_to_order) == 1
    assert "防膨胀" in refund_to_order[0].note


def test_merge_and_extra_context_inject_semantic_layer():
    """merge_retrieved_info 补齐公式，add_extra_context 筛选相关表关联"""
    runtime = _FakeRuntime(
        {
            "meta_mysql_repository": _FakeMetaRepo(),
            "dw_mysql_repository": _FakeDWRepo(),
        }
    )
    merged = asyncio.run(
        merge_retrieved_info(
            {
                "query": "净销售额是多少",
                "retrieved_column_infos": [
                    ColumnInfo(
                        id="fact_order.order_amount",
                        name="order_amount",
                        type="decimal(10,2)",
                        role="measure",
                        examples=[],
                        description="订单金额",
                        alias=[],
                        table_id="fact_order",
                    ),
                    ColumnInfo(
                        id="fact_refund.refund_amount",
                        name="refund_amount",
                        type="decimal(10,2)",
                        role="measure",
                        examples=[],
                        description="退款金额",
                        alias=[],
                        table_id="fact_refund",
                    ),
                ],
                "retrieved_metric_infos": [
                    MetricInfo(
                        id="m1",
                        name="净销售额",
                        description="净销售额",
                        relevant_columns=["fact_order.order_amount"],
                        alias=[],
                    )
                ],
                "retrieved_value_infos": [],
            },  # type: ignore[arg-type]
            runtime,  # type: ignore[arg-type]
        )
    )
    assert merged["metric_infos"][0]["sql_expr"].startswith("COALESCE")

    extra = asyncio.run(
        add_extra_context(
            {"table_infos": merged["table_infos"]},  # type: ignore[arg-type]
            runtime,  # type: ignore[arg-type]
        )
    )
    assert any(
        r["from"] == "fact_refund.order_id" and r["to"] == "fact_order.order_id"
        for r in extra["table_relations"]
    )


def test_search_local_sql_examples_excludes_exact_match():
    """本地词法召回应能匹配相似问法，且排除完全相同的问题防止评测泄漏"""
    hits = search_local_sql_examples("2025年第一季度的总销售额是多少")
    assert len(hits) > 0
    assert all(h["question"] != "2025年第一季度的总销售额是多少" for h in hits)


def test_recall_sql_example_prefers_qdrant_and_fallbacks_to_local():
    """有 Qdrant 结果时走向量召回，无 Qdrant 时自动降级本地词法召回"""
    qdrant_runtime = _FakeRuntime(
        {
            "embedding_client": _FakeEmbedding(),
            "sql_example_qdrant_repository": _FakeSQLExampleRepo(
                [
                    SQLExample(
                        id="e1",
                        question="华东地区总销售额",
                        sql="SELECT SUM(order_amount) FROM fact_order",
                    )
                ]
            ),
        }
    )
    res1 = asyncio.run(
        recall_sql_example(
            {"query": "华南地区总销售额是多少", "keywords": ["华南", "销售额"]},  # type: ignore[arg-type]
            qdrant_runtime,  # type: ignore[arg-type]
        )
    )
    assert len(res1["retrieved_sql_examples"]) == 1
    assert res1["retrieved_sql_examples"][0]["question"] == "华东地区总销售额"

    fallback_runtime = _FakeRuntime({})
    res2 = asyncio.run(
        recall_sql_example(
            {"query": "2025年华东地区的销售额是多少", "keywords": ["华东", "销售额"]},  # type: ignore[arg-type]
            fallback_runtime,  # type: ignore[arg-type]
        )
    )
    assert len(res2["retrieved_sql_examples"]) > 0


def test_generate_sql_injects_relations_and_examples():
    """generate_sql 提示词应包含表间防膨胀约束与标杆 SQL 示例"""
    fake_llm = _RecordingChatModel(responses=["SELECT 1"])
    orig_llm = generate_sql_module.llm
    generate_sql_module.llm = fake_llm
    try:
        runtime = _FakeRuntime({})
        out = asyncio.run(
            generate_sql(
                {
                    "query": "查净销售额",
                    "table_infos": [],
                    "metric_infos": [],
                    "table_relations": [{"from": "fact_refund.order_id", "to": "fact_order.order_id", "note": "防膨胀"}],
                    "retrieved_sql_examples": [{"question": "示例问", "sql": "SELECT 1"}],
                    "date_info": {"date": "2026-12-11", "weekday": "Friday", "quarter": "Q4"},
                    "db_info": {"dialect": "mysql", "version": "8.0"},
                },  # type: ignore[arg-type]
                runtime,  # type: ignore[arg-type]
            )
        )
        assert out["sql"] == "SELECT 1"
        sent = fake_llm.prompts[-1]
        assert "防膨胀" in sent
        assert "示例问" in sent
    finally:
        generate_sql_module.llm = orig_llm
