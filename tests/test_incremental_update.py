"""
增量更新测试

覆盖商品管道两层增量逻辑：
- 内容哈希跳过：内容未变化的记录复用上次对齐结论，不调 LLM；
  内容变化或品类措辞变化时重新对齐；时变字段（采集时间）不影响哈希
- 下架标记：本次抓取未出现的 active 商品标 inactive 并从三层索引摘除；
  review/excluded 不受影响；空抓取宁可不更新
"""

import asyncio
import json
from pathlib import Path

import pytest

from app.entities.product_knowledge import ProductKnowledge
from app.pipeline.dedup import compute_content_hash
from app.services.product_pipeline_service import ProductPipelineService

CATEGORY_ENUM = ["手机数码", "家用电器"]


def make_record(
    pid: str,
    name: str,
    category: str,
    captured_at: str = "2026-11-29T00:00:00Z",
    **overrides,
) -> dict:
    record = {
        "id": "",
        "source_domain": "mall.example.com",
        "source_product_id": pid,
        "source_url": f"https://mall.example.com/item/{pid}",
        "name": name,
        "category": category,
        "brand": "测试品牌",
        "description": "测试描述",
        "review_summary": "好评居多",
        "price_range": {
            "min": 99.0,
            "max": 199.0,
            "currency": "CNY",
            "captured_at": captured_at,
        },
        "attributes": {"容量": "10000mAh"},
        "aliases": ["充电宝"],
        "captured_at": captured_at,
    }
    record.update(overrides)
    return record


# ===== 内容哈希纯函数 =====


def test_content_hash_stable_across_capture_time():
    """采集时间变化不改变哈希（时变字段被排除）"""

    a = make_record(
        "p1", "Anker 充电宝", "充电配件", captured_at="2026-11-28T10:00:00Z"
    )
    b = make_record(
        "p1", "Anker 充电宝", "充电配件", captured_at="2026-11-29T18:00:00Z"
    )
    assert compute_content_hash(a) == compute_content_hash(b)


def test_content_hash_sensitive_to_content_change():
    """名称/描述/价格任一变化都必须改变哈希"""

    base = make_record("p1", "Anker 充电宝", "充电配件")
    name_changed = make_record("p1", "Anker 充电宝 Pro", "充电配件")
    desc_changed = make_record("p1", "Anker 充电宝", "充电配件", description="新描述")
    price_changed = make_record(
        "p1",
        "Anker 充电宝",
        "充电配件",
        **{
            "price_range": {
                "min": 89.0,
                "max": 199.0,
                "currency": "CNY",
                "captured_at": "2026-11-29T00:00:00Z",
            }
        },
    )
    ref = compute_content_hash(base)
    assert compute_content_hash(name_changed) != ref
    assert compute_content_hash(desc_changed) != ref
    assert compute_content_hash(price_changed) != ref


# ===== Fake 组件 =====


class SpyAligner:
    """记录 align 调用，确定性映射 智能设备->手机数码"""

    def __init__(self):
        self.calls: list[str] = []

    async def align(self, category: str, candidates: list[str], name: str = ""):
        from app.pipeline.alignment import AlignmentResult

        self.calls.append(category)
        if category == "智能设备":
            return AlignmentResult("手机数码", 0.95, "穿戴设备属手机数码")
        return AlignmentResult("", 0.3, "枚举中无对应品类")


class FakeMetaRepository:
    def __init__(self, entities: list[ProductKnowledge] | None = None):
        self.entities = {e.id: e for e in (entities or [])}

    async def get_by_ids(self, ids: list[str]):
        return [self.entities[i] for i in ids if i in self.entities]

    async def list_active_not_in(self, ids: list[str]):
        return [
            e
            for e in self.entities.values()
            if e.status == "active" and e.id not in ids
        ]

    async def mark_inactive(self, ids: list[str], updated_at: str):
        changed = 0
        for i in ids:
            if i in self.entities and self.entities[i].status == "active":
                self.entities[i].status = "inactive"
                changed += 1
        return changed

    async def upsert_product_knowledges(self, entities):
        for entity in entities:
            self.entities[entity.id] = entity


class FakeDWRepository:
    async def get_column_values(self, table: str, column: str, limit: int):
        return list(CATEGORY_ENUM)


class FakeQdrantRepository:
    def __init__(self):
        self.deleted: list[str] = []

    async def ensure_collection(self):
        pass

    async def upsert(self, ids, embeddings, payloads):
        pass

    async def delete_by_product_ids(self, ids):
        self.deleted.extend(ids)


class FakeProductESRepository:
    def __init__(self):
        self.deleted: list[str] = []

    async def ensure_index(self):
        pass

    async def index(self, entities):
        pass

    async def delete_by_ids(self, ids):
        self.deleted.extend(ids)


class FakeValueESRepository:
    def __init__(self):
        self.deleted: list[str] = []

    async def index(self, value_infos):
        pass

    async def delete_by_ids(self, ids):
        self.deleted.extend(ids)


class FakeEmbeddingClient:
    async def aembed_documents(self, texts):
        return [[0.1, 0.2] for _ in texts]


def make_service(meta: FakeMetaRepository, aligner: SpyAligner):
    qdrant = FakeQdrantRepository()
    es = FakeProductESRepository()
    value_es = FakeValueESRepository()
    service = ProductPipelineService(
        product_meta_repository=meta,
        dw_mysql_repository=FakeDWRepository(),
        product_qdrant_repository=qdrant,
        value_es_repository=value_es,
        product_es_repository=es,
        embedding_client=FakeEmbeddingClient(),
        category_aligner=aligner,
    )
    return service, qdrant, es, value_es


def write_sample(tmp_path: Path, records: list[dict]) -> Path:
    path = tmp_path / "collected.json"
    path.write_text(
        json.dumps({"products": records}, ensure_ascii=False), encoding="utf-8"
    )
    return path


# ===== 管道端到端（两轮跑同一份数据）=====


def test_second_run_skips_llm_and_reuses_alignment(tmp_path):
    """同数据两轮：首轮走 LLM 对齐，第二轮内容未变零 LLM 调用"""

    records = [
        make_record("p1", "Anker 充电宝", "手机数码"),
        make_record("p2", "测试智能手表", "智能设备"),
    ]
    sample = write_sample(tmp_path, records)
    meta = FakeMetaRepository()
    aligner = SpyAligner()
    service, *_ = make_service(meta, aligner)

    first = asyncio.run(service.run(sample))
    assert first["active"] == 2
    assert len(aligner.calls) == 1  # 仅 智能设备 需要 LLM

    second = asyncio.run(service.run(sample))
    assert len(aligner.calls) == 1  # 第二轮零 LLM 调用
    assert second["unchanged"] == 2
    assert second["active"] == 2
    # 映射品类被复用，LLM 映射记录仍是 active 且品类正确
    p2 = next(e for e in meta.entities.values() if e.source_url.endswith("p2"))
    assert p2.category == "手机数码"
    assert p2.status == "active"


def test_content_change_triggers_realignment(tmp_path):
    """内容变化（价格）的记录必须重新走 LLM 对齐"""

    sample = write_sample(tmp_path, [make_record("p1", "Anker 充电宝", "充电配件")])
    meta = FakeMetaRepository()
    aligner = SpyAligner()
    service, *_ = make_service(meta, aligner)
    asyncio.run(service.run(sample))

    changed = write_sample(
        tmp_path,
        [
            make_record(
                "p1",
                "Anker 充电宝",
                "充电配件",
                **{
                    "price_range": {
                        "min": 89.0,
                        "max": 199.0,
                        "currency": "CNY",
                        "captured_at": "x",
                    }
                },
            )
        ],
    )
    report = asyncio.run(service.run(changed))
    assert report["unchanged"] == 0


def test_unchanged_review_record_stays_review_without_llm(tmp_path):
    """上次低置信进审核的记录，内容未变时保持 review 且不再调 LLM"""

    records = [make_record("p3", "测试宠物喂食器", "宠物用品")]
    sample = write_sample(tmp_path, records)
    meta = FakeMetaRepository()
    aligner = SpyAligner()
    service, *_ = make_service(meta, aligner)

    first = asyncio.run(service.run(sample))
    assert first["review"] == ["测试宠物喂食器"]
    second = asyncio.run(service.run(sample))
    assert len(aligner.calls) == 1  # 第二轮不再调用
    assert second["review"] == ["测试宠物喂食器"]


def test_missing_product_marked_inactive_and_removed_from_index(tmp_path):
    """本轮未出现的 active 商品：meta 标 inactive，三层索引摘除"""

    sample = write_sample(
        tmp_path,
        [make_record("p1", "Anker 充电宝", "充电配件")],
    )
    meta = FakeMetaRepository()
    aligner = SpyAligner()
    service, qdrant, es, value_es = make_service(meta, aligner)
    asyncio.run(service.run(sample))

    # 模拟上一轮遗留的商品，本轮抓取中不存在
    ghost = ProductKnowledge(
        id="g" * 64,
        source_domain="mall.example.com",
        source_url="https://mall.example.com/item/ghost",
        name="下架旧商品",
        category="手机数码",
        brand="旧品牌",
        status="active",
    )
    meta.entities[ghost.id] = ghost

    report = asyncio.run(service.run(sample))
    assert report["deactivated"] == ["下架旧商品"]
    assert ghost.status == "inactive"
    assert qdrant.deleted == [ghost.id]
    assert es.deleted == [ghost.id]
    # 取值回流同步摘除（id 规则 dim_product.product_name.{name}）
    assert value_es.deleted == ["dim_product.product_name.下架旧商品"]


def test_empty_crawl_skips_deactivation(tmp_path):
    """抓取 0 条时跳过下架标记，防止采集故障误清空整个知识库"""

    sample = write_sample(
        tmp_path,
        [make_record("p1", "Anker 充电宝", "手机数码")],
    )
    meta = FakeMetaRepository()
    aligner = SpyAligner()
    service, qdrant, es, value_es = make_service(meta, aligner)
    asyncio.run(service.run(sample))

    empty = write_sample(tmp_path, [])
    report = asyncio.run(service.run(empty))
    assert report["deactivated"] == []
    assert qdrant.deleted == [] and es.deleted == [] and value_es.deleted == []
    # 既有 active 记录保持不动
    p1 = next(e for e in meta.entities.values() if e.source_url.endswith("p1"))
    assert p1.status == "active"


def test_review_records_not_demoted_by_crawl(tmp_path):
    """下架只降级 active：review 记录不因本轮未出现而被改写"""

    sample = write_sample(tmp_path, [make_record("p1", "Anker 充电宝", "充电配件")])
    meta = FakeMetaRepository()
    aligner = SpyAligner()
    service, *_ = make_service(meta, aligner)
    asyncio.run(service.run(sample))

    # 审核清单里的记录本轮没被抓到
    pet = ProductKnowledge(
        id="r" * 64,
        source_domain="mall.example.com",
        source_url="https://mall.example.com/item/pet",
        name="待审商品",
        category="宠物用品",
        brand="测试",
        status="review",
    )
    meta.entities[pet.id] = pet

    write_sample(tmp_path, [])  # 空抓取也不该动它
    asyncio.run(
        service.run(
            write_sample(tmp_path, [make_record("p1", "Anker 充电宝", "充电配件")])
        )
    )
    assert pet.status == "review"


@pytest.mark.parametrize("name,category", [("Anker 充电宝", "手机数码")])
def test_content_hash_field_persisted(tmp_path, name, category):
    """哈希确实持久化到入库实体：第二轮同数据报告 unchanged>=1"""

    records = [make_record("p1", name, category)]
    sample = write_sample(tmp_path, records)
    meta = FakeMetaRepository()
    service, *_ = make_service(meta, SpyAligner())
    asyncio.run(service.run(sample))

    entity = next(iter(meta.entities.values()))
    assert entity.content_hash  # 哈希随实体入库

    report = asyncio.run(service.run(sample))
    assert report["unchanged"] == 1  # 下轮比对命中，证明哈希可复现
