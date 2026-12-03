"""
商品知识管道单元测试

覆盖清洗器 去重器和第四路召回节点的核心规则。
除 recall_product 用 fake repository 外全部为纯函数测试，可离线运行。
运行：uv run pytest tests/ -v
"""

import asyncio

import pytest

from app.agent.state import ProductKnowledgeState
from app.pipeline.cleaner import (
    clean_description,
    compress_review_summary,
    mask_pii,
    normalize_price_range,
    strip_html,
)
from app.pipeline.dedup import (
    compute_fingerprint,
    dedup_records,
    merge_records,
    normalize_url,
)

# ===== 清洗器 =====


def test_strip_html_removes_tags_and_noise():
    assert strip_html("<p>大容量<br>快充</p>") == "大容量 快充"
    assert strip_html("<div>a</div><span>b</span>") == "a b"
    assert strip_html("") == ""
    assert strip_html(None) == ""


def test_mask_pii_phone_email_id_card():
    text = "客服电话 13812345678，邮箱 service@mall.com，身份证 330106199001011234"
    masked = mask_pii(text)
    assert "13812345678" not in masked
    assert "service@mall.com" not in masked
    assert "330106199001011234" not in masked
    assert masked.count("[已脱敏]") == 3


def test_mask_pii_keeps_normal_numbers():
    """普通数值（价格 容量 型号）不应被误杀"""
    text = "20000mAh 售价199元 重量约190g 型号SP10001"
    assert mask_pii(text) == text


def test_normalize_price_range_valid():
    result = normalize_price_range(
        {"min": 199.0, "max": 249.0, "currency": "CNY"}, "2026-11-20"
    )
    assert result == {
        "min": 199.0,
        "max": 249.0,
        "currency": "CNY",
        "captured_at": "2026-11-20",
    }


@pytest.mark.parametrize(
    "raw",
    [
        {},
        None,
        {"min": "abc", "max": 10},
        {"min": 0, "max": 10},
        {"min": 100, "max": 50},
    ],
)
def test_normalize_price_range_invalid_returns_empty(raw):
    assert normalize_price_range(raw, "t") == {}


def test_compress_review_summary_hard_truncate():
    long_text = "好评率90%。" + "很好用" * 200
    compressed = compress_review_summary(long_text, max_len=100)
    assert len(compressed) <= 100


def test_clean_description_combined():
    text = "<p>咨询请拨 13812345678</p>  商品详情"
    result = clean_description(text)
    assert "<p>" not in result
    assert "13812345678" not in result
    assert "[已脱敏]" in result


# ===== 去重器 =====


def test_normalize_url_strips_tracking_and_case():
    base = "https://Mall.example.com/item/SP10001/?utm=home"
    assert normalize_url(base) == "https://mall.example.com/item/SP10001"
    # 同一路径不同跟踪参数归一化后一致
    assert (
        normalize_url("https://mall.example.com/item/SP10001?from=search&kw=x")
        == "https://mall.example.com/item/SP10001"
    )


def test_fingerprint_stable_across_formatting():
    """品牌和名称的格式差异（大小写 空格 标点）不影响指纹"""
    f1 = compute_fingerprint("苹果", "iPhone 15 Pro")
    f2 = compute_fingerprint("苹果", "iPhone15Pro")
    f3 = compute_fingerprint("苹果", "iphone  15 pro！")
    assert f1 == f2 == f3
    assert f1 != compute_fingerprint("苹果", "iPhone 14 Pro")


def test_merge_records_fills_missing_fields():
    target = {"name": "A", "brand": "B", "price_range": {"min": 1, "max": 2}}
    candidate = {"name": "A", "brand": "", "description": "补充描述"}
    merged = merge_records(target, candidate)
    # 已有字段不被覆盖，空字段被补位
    assert merged["price_range"] == {"min": 1, "max": 2}
    assert merged["description"] == "补充描述"


def test_dedup_records_merges_same_fingerprint():
    fp = "same-fp"
    r1 = {
        "id": "a",
        "fingerprint": fp,
        "name": "X",
        "description": "",
        "price_range": {"min": 1},
    }
    r2 = {
        "id": "b",
        "fingerprint": fp,
        "name": "X",
        "description": "补充",
        "price_range": {},
    }
    records, merged_count = dedup_records([r1, r2])
    assert merged_count == 1
    assert len(records) == 1
    # 后出现的记录补前者的空位
    assert records[0]["description"] == "补充"
    assert records[0]["id"] == "a"


def test_dedup_records_without_fingerprint_kept_separately():
    records, merged_count = dedup_records(
        [{"id": "a", "fingerprint": ""}, {"id": "b", "fingerprint": ""}]
    )
    assert merged_count == 0
    assert len(records) == 2


# ===== 第四路召回节点（fake repository）=====


class FakeProductESRepository:
    """fake 返回 ProductKnowledge 实体，与真实 ES 仓储的返回契约一致"""

    def __init__(self, results_by_keyword: dict[str, list]):
        self.results_by_keyword = results_by_keyword

    async def search(self, keyword: str, limit: int = 5, **kwargs):
        return self.results_by_keyword.get(keyword, [])[:limit]


class FakeProductQdrantRepository:
    def __init__(self, results: list):
        self.results = results

    async def search(self, embedding, limit: int = 5, **kwargs):
        return self.results[:limit]


class FakeEmbeddingClient:
    async def aembed_query(self, text: str) -> list[float]:
        return [0.1, 0.2]


class FakeRuntime:
    def __init__(self, context: dict):
        self._context = context
        self.events = []

    @property
    def context(self):
        return self._context

    @property
    def stream_writer(self):
        def writer(event):
            self.events.append(event)

        return writer


def make_product(pid: str, name: str) -> ProductKnowledgeState:
    from app.entities.product_knowledge import ProductKnowledge

    entity = ProductKnowledge(
        id=pid,
        source_domain="mall.example.com",
        source_url=f"https://mall.example.com/item/{pid}",
        name=name,
        category="手机数码",
        brand="测试",
        status="active",
    )
    return entity


def test_recall_product_merges_es_and_semantic_results():
    """ES 与语义两路命中同一商品时按 id 去重，不同商品合并"""
    from app.agent.nodes.recall_product import recall_product

    es_product = make_product("p1", "Anker 移动电源")
    semantic_product = make_product("p2", "小米手环 8")

    runtime = FakeRuntime(
        {
            "product_es_repository": FakeProductESRepository({"充电宝": [es_product]}),
            "product_qdrant_repository": FakeProductQdrantRepository(
                [es_product, semantic_product]
            ),
            "embedding_client": FakeEmbeddingClient(),
        }
    )
    state = {"query": "充电宝卖得怎么样", "keywords": ["充电宝", "移动电源"]}

    result = asyncio.run(recall_product(state, runtime))  # type: ignore[arg-type]
    names = [p["name"] for p in result["retrieved_product_knowledges"]]
    # p1 被 ES 和语义双路命中只保留一份，p2 由语义补充
    assert names.count("Anker 移动电源") == 1
    assert "小米手环 8" in names
    statuses = [(e["step"], e["status"]) for e in runtime.events]
    assert ("召回商品知识", "running") in statuses
    assert ("召回商品知识", "success") in statuses


def test_recall_product_empty_when_no_hit():
    from app.agent.nodes.recall_product import recall_product

    runtime = FakeRuntime(
        {
            "product_es_repository": FakeProductESRepository({}),
            "product_qdrant_repository": FakeProductQdrantRepository([]),
            "embedding_client": FakeEmbeddingClient(),
        }
    )
    state = {"query": "统计销售额", "keywords": ["销售额"]}

    result = asyncio.run(recall_product(state, runtime))  # type: ignore[arg-type]
    assert result == {"retrieved_product_knowledges": []}
