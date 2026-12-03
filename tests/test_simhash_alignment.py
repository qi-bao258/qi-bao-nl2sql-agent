"""
M3 测试：simhash 近似去重 + LLM 品类自动对齐

覆盖四块：
1. simhash 单元：校准回归（近重复对与不同商品的距离分割）
2. 近似去重集成：分组合并 空字段补位
3. LLM 对齐器：输出解析 代码围栏 幻觉枚举拒绝
4. 离线端到端：波次2采集产物 -> 清洗 -> 精确+simhash去重 -> 三态对齐

全部离线运行，LLM 用 Fake 对齐器替代。
"""

import asyncio
from pathlib import Path

from app.pipeline.alignment import LLMCategoryAligner
from app.pipeline.dedup import dedup_near_duplicates, dedup_records
from app.pipeline.simhash import hamming_distance, simhash64
from app.services.product_pipeline_service import ProductPipelineService

# DW dim_product.category 的真实枚举（与 docker/mysql/dw.sql 一致）
CATEGORY_ENUM = {"手机数码", "家用电器", "鞋靴", "服饰", "食品饮料", "休闲零食"}


# ===== 1. simhash 单元（校准回归） =====


def test_simhash_identical_text_distance_zero():
    assert (
        hamming_distance(
            simhash64("anker 安克移动电源 20000mah"),
            simhash64("Anker 安克移动电源 20000MAH"),
        )
        == 0
    )


def test_simhash_near_duplicate_within_threshold():
    """尾部小差异的跨站标题变体：距离必须 <=3"""

    a = "Anker 安克移动电源 20000mAh 快充版"
    b = "Anker 安克移动电源 20000mAh 65W快充版"
    assert hamming_distance(simhash64(a), simhash64(b)) <= 3


def test_simhash_different_products_above_threshold():
    """不同商品：距离必须 >=4，否则阈值 3 会误合并"""

    a = "Anker 安克移动电源 20000mAh 快充版"
    c = "海尔电热水器 60L 变频速热"
    d = "小米移动电源 3 20000mAh 超级闪充版"
    assert hamming_distance(simhash64(a), simhash64(c)) >= 4
    assert hamming_distance(simhash64(a), simhash64(d)) >= 4


# ===== 2. 近似去重集成 =====


def test_dedup_near_duplicates_merges_and_fills():
    records = [
        {
            "name": "Anker 安克移动电源 20000mAh 快充版",
            "brand": "Anker",
            "category": "手机数码",
            "description": "完整描述",
            "price_range": {"min": 129},
        },
        {
            "name": "Anker 安克移动电源 20000mAh 65W快充版",
            "brand": "Anker",
            "category": "手机数码",
            "description": "",
            "aliases": ["安克充电宝"],
        },
        {"name": "海尔电热水器 60L 变频速热", "brand": "海尔", "category": "家用电器"},
    ]
    merged, count = dedup_near_duplicates(records)

    assert count == 1
    assert len(merged) == 2
    keeper = [r for r in merged if "Anker" in r["name"]][0]
    # 骨架保留首条的非空字段，被合并条的空字段被补位
    assert keeper["description"] == "完整描述"
    assert keeper["aliases"] == ["安克充电宝"]


def test_exact_and_near_dedup_compose():
    """精确指纹先合并，simhash 再兜底近似变体"""

    records = [
        {"name": "Anker 安克移动电源 20000mAh 快充版", "brand": "Anker"},
        {"name": "Anker 安克移动电源 20000mAh 快充版", "brand": "Anker"},
        {"name": "Anker 安克移动电源 20000mAh 65W快充版", "brand": "Anker"},
    ]
    from app.pipeline.dedup import compute_fingerprint

    for r in records:
        r["fingerprint"] = compute_fingerprint(r["brand"], r["name"])
    exact_merged, exact_count = dedup_records(records)
    assert exact_count == 1  # 前两条精确指纹一致
    near_merged, near_count = dedup_near_duplicates(exact_merged)
    assert near_count == 1  # 变体被 simhash 合并
    assert len(near_merged) == 1


# ===== 3. LLM 对齐器解析 =====


def make_aligner(response_text: str) -> LLMCategoryAligner:
    class FakeLLM:
        async def ainvoke(self, prompt):
            return type("R", (), {"content": response_text})()

    return LLMCategoryAligner(FakeLLM())


def test_aligner_parses_plain_json():
    aligner = make_aligner(
        '{"category": "手机数码", "confidence": 0.95, "reason": "语义等价"}'
    )
    result = aligner._parse_response(
        '{"category": "手机数码", "confidence": 0.95}', sorted(CATEGORY_ENUM)
    )
    assert result.category == "手机数码"
    assert result.confidence == 0.95


def test_aligner_parses_code_fenced_json():
    aligner = make_aligner('```json\n{"category": "家用电器", "confidence": 0.92}\n```')
    result = aligner._parse_response(
        '噪声```json\n{"category": "家用电器", "confidence": 0.92}\n```噪声',
        sorted(CATEGORY_ENUM),
    )
    assert result.category == "家用电器"


def test_aligner_rejects_hallucinated_category():
    """LLM 映射出枚举外的值必须被拒绝（幻觉防线）"""

    aligner = make_aligner('{"category": "宠物用品", "confidence": 0.99}')
    result = aligner._parse_response(
        '{"category": "宠物用品", "confidence": 0.99}', sorted(CATEGORY_ENUM)
    )
    assert result.category == ""
    assert "不在枚举内" in result.reason


def test_aligner_llm_failure_returns_review_signal():
    """LLM 调用异常按低置信处理，管道转入人工审核不中断"""

    class BrokenLLM:
        async def ainvoke(self, prompt):
            raise RuntimeError("下游超时")

    aligner = LLMCategoryAligner(BrokenLLM())
    result = asyncio.run(aligner.align("智能设备", sorted(CATEGORY_ENUM), "测试商品"))
    assert result.category == ""
    assert result.confidence == 0.0


# ===== 4. 离线端到端：采集产物 -> 清洗 -> 去重 -> 三态对齐 =====


class FakeDWRepository:
    async def get_column_values(self, table: str, column: str, limit: int):
        return sorted(CATEGORY_ENUM)


class FakeAligner:
    """确定性 Fake：智能设备->手机数码(高置信)，宠物用品->低置信"""

    async def align(self, category: str, candidates: list[str], name: str = ""):
        from app.pipeline.alignment import AlignmentResult

        if category == "智能设备":
            return AlignmentResult("手机数码", 0.95, "穿戴设备属手机数码")
        return AlignmentResult("", 0.3, "枚举中无对应品类")


def make_service(aligner) -> ProductPipelineService:
    """只用 DW 假仓储驱动对齐与去重逻辑，其余仓储传 None 占位"""

    return ProductPipelineService(
        product_meta_repository=None,
        dw_mysql_repository=FakeDWRepository(),
        product_qdrant_repository=None,
        value_es_repository=None,
        product_es_repository=None,
        embedding_client=None,
        category_aligner=aligner,
    )


def load_wave2_records() -> list[dict]:
    """从仓库 fixtures 现场采集出波次2 数据

    不读 data/collected_products.json——那是会被真实采集
    （如京东 http 模式）覆盖的运行时产物，测试必须离线自给。
    """

    import asyncio
    import tempfile

    from app.collector.collector import run_collection
    from app.collector.config import CollectorConfig
    from app.collector.fetcher import FileFetcher

    config = CollectorConfig(
        mode="fixtures",
        fixtures_dir="data/fixtures",
        allowed_domains=["mall.example.com", "shop.example.com", "bazaar.example.net"],
        user_agent="shopkeeper-agent-research-bot/0.1 (+contact@example.com)",
        request_interval=0,
        interval_jitter=0,
        seed_urls=[
            "https://mall.example.com/item/1001",
            "https://mall.example.com/item/1002",
            "https://mall.example.com/item/1004",
            "https://shop.example.com/product/2001",
            "https://shop.example.com/product/2002",
            "https://bazaar.example.net/product/3001",
            "https://bazaar.example.net/product/3002",
            "https://bazaar.example.net/product/3003",
        ],
    )
    with tempfile.TemporaryDirectory() as tmp:
        result = asyncio.run(
            run_collection(
                config,
                FileFetcher("data/fixtures"),
                Path(tmp) / "manifest.json",
                Path(tmp) / "out.json",
            )
        )
    return result["products"]


def test_wave2_e2e_dedup_and_alignment():
    """波次2 端到端：8 条采集记录收敛为 5 类状态正确的记录"""

    service = make_service(FakeAligner())
    records = load_wave2_records()
    assert len(records) == 8

    cleaned = service._clean_and_structure(records)
    deduped, exact_merged = dedup_records(cleaned)
    deduped, near_merged = dedup_near_duplicates(deduped)
    # 近重复：3001（65W快充版 变体）并入 1001
    assert near_merged == 1
    ankers = [r for r in deduped if "Anker" in r.get("name", "")]
    assert len(ankers) == 1
    # 合并保留首条的 id 与完整信息
    assert ankers[0]["source_product_id"] == "1001"

    aligned, enum = asyncio.run(service._align_categories(deduped))
    by_id = {r.get("source_product_id"): r for r in aligned}

    # 枚举直过：零 LLM 成本
    assert by_id["1002"]["status"] == "active"
    assert by_id["2001"]["status"] == "active"
    assert by_id["2002"]["status"] == "active"
    # LLM 高置信映射：品类改写为枚举值，原始标签留痕
    assert by_id["3002"]["status"] == "active"
    assert by_id["3002"]["category"] == "手机数码"
    assert by_id["3002"]["category_raw"] == "智能设备"
    assert by_id["3002"]["alignment"]["confidence"] == 0.95
    # 低置信：人工审核清单，绝不静默入库
    assert by_id["3003"]["status"] == "review"
    # 缺名称：pending
    assert by_id["1004"]["status"] == "pending"


def test_wave2_alignment_without_aligner_is_backward_compatible():
    """未注入对齐器时保持 M1 行为：枚举外一律 excluded"""

    service = make_service(None)
    records = load_wave2_records()
    cleaned = service._clean_and_structure(records)
    aligned, _ = asyncio.run(service._align_categories(cleaned))

    statuses = {r.get("source_product_id"): r["status"] for r in aligned}
    assert statuses["3002"] == "excluded"
    assert statuses["3003"] == "excluded"
