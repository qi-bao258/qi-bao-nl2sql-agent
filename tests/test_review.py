"""
人工审核入口测试

用 fake 仓储覆盖 decide 的裁决契约：
- 放行：品类校验 -> 状态/品类更新 -> 三层索引被调用
- 排除：仅状态更新，不触索引
- 非法输入：品类不在枚举、状态非 review、记录不存在
"""

import asyncio

import pytest

from app.entities.product_knowledge import ProductKnowledge
from app.services.product_pipeline_service import ProductPipelineService


def make_entity(id: str, name: str, status: str = "review") -> ProductKnowledge:
    return ProductKnowledge(
        id=id,
        source_domain="mall.example.com",
        source_url=f"https://mall.example.com/item/{id[:8]}",
        name=name,
        category="宠物用品",
        brand="测试品牌",
        status=status,
        updated_at="2026-11-28T00:00:00+00:00",
    )


class FakeMetaRepository:
    """内存版真相源仓储：按 id 存取，记录保存次数"""

    def __init__(self, entities: list[ProductKnowledge]):
        self.entities = {e.id: e for e in entities}
        self.saved: list[ProductKnowledge] = []

    async def get_by_id(self, product_id: str):
        return self.entities.get(product_id)

    async def list_by_status(self, status: str):
        return [e for e in self.entities.values() if e.status == status]

    async def save(self, entity: ProductKnowledge):
        self.entities[entity.id] = entity
        self.saved.append(entity)

    async def upsert_product_knowledges(self, entities):
        for entity in entities:
            self.entities[entity.id] = entity


class FakeDWRepository:
    """返回固定的品类枚举"""

    def __init__(self, categories: list[str]):
        self.categories = categories

    async def get_column_values(self, table: str, column: str, limit: int):
        return self.categories


class FakeQdrantRepository:
    def __init__(self):
        self.upsert_calls = 0
        self.ensure_calls = 0

    async def ensure_collection(self):
        self.ensure_calls += 1

    async def upsert(self, ids, embeddings, payloads):
        self.upsert_calls += 1


class FakeProductESRepository:
    def __init__(self):
        self.indexed: list = []

    async def ensure_index(self):
        pass

    async def index(self, entities):
        self.indexed.extend(entities)


class FakeValueESRepository:
    def __init__(self):
        self.values: list = []

    async def index(self, value_infos):
        self.values.extend(v.value for v in value_infos)


class FakeEmbeddingClient:
    async def aembed_documents(self, texts):
        return [[0.1, 0.2] for _ in texts]

    async def aembed_query(self, text):
        return [0.1, 0.2]


def make_service(meta: FakeMetaRepository, dw_categories: list[str]):
    qdrant = FakeQdrantRepository()
    es = FakeProductESRepository()
    value_es = FakeValueESRepository()
    service = ProductPipelineService(
        product_meta_repository=meta,
        dw_mysql_repository=FakeDWRepository(dw_categories),
        product_qdrant_repository=qdrant,
        value_es_repository=value_es,
        product_es_repository=es,
        embedding_client=FakeEmbeddingClient(),
    )
    return service, qdrant, es, value_es


def test_approve_updates_meta_and_indexes():
    """放行：状态转 active、品类改写、三层索引与取值回流生效"""

    meta = FakeMetaRepository([make_entity("a" * 64, "宠物自动喂食器")])
    service, qdrant, es, value_es = make_service(meta, ["手机数码", "家用电器"])

    entity = asyncio.run(service.decide("a" * 64, approved=True, category="家用电器"))

    assert entity.status == "active"
    assert entity.category == "家用电器"
    assert len(meta.saved) == 1
    # 索引侧：qdrant upsert、ES 商品索引、取值回流各发生一次
    assert qdrant.upsert_calls == 1
    assert [e.name for e in es.indexed] == ["宠物自动喂食器"]
    assert value_es.values == ["宠物自动喂食器"]


def test_approve_rejects_category_outside_enum():
    """人工输入枚举外的品类必须被拒绝，真相源保持 review 不动"""

    meta = FakeMetaRepository([make_entity("b" * 64, "宠物自动喂食器")])
    service, qdrant, es, value_es = make_service(meta, ["手机数码", "家用电器"])

    with pytest.raises(ValueError, match="DW 枚举"):
        asyncio.run(service.decide("b" * 64, approved=True, category="宠物用品"))

    assert meta.entities["b" * 64].status == "review"
    assert not meta.saved
    assert qdrant.upsert_calls == 0 and not es.indexed and not value_es.values


def test_approve_requires_category():
    """放行时缺品类参数直接拒绝"""

    meta = FakeMetaRepository([make_entity("c" * 64, "商品C")])
    service, *_ = make_service(meta, ["手机数码"])

    with pytest.raises(ValueError, match="DW 枚举"):
        asyncio.run(service.decide("c" * 64, approved=True))


def test_reject_only_updates_meta():
    """排除：只更新真相源，不触碰任何索引"""

    meta = FakeMetaRepository([make_entity("d" * 64, "商品D")])
    service, qdrant, es, value_es = make_service(meta, ["手机数码"])

    entity = asyncio.run(service.decide("d" * 64, approved=False))

    assert entity.status == "excluded"
    assert entity.category == "宠物用品"  # 原始品类保留供审计
    assert qdrant.upsert_calls == 0 and not es.indexed and not value_es.values


def test_decide_refuses_non_review_status():
    """active/pending/excluded 记录不允许重复裁决"""

    for status in ("active", "pending", "excluded"):
        meta = FakeMetaRepository([make_entity("e" * 64, "商品E", status=status)])
        service, *_ = make_service(meta, ["手机数码"])
        with pytest.raises(ValueError, match="仅 review"):
            asyncio.run(service.decide("e" * 64, approved=True, category="手机数码"))


def test_decide_returns_none_for_missing_record():
    """不存在的 id 返回 None 而不是报错，由调用方决定提示方式"""

    meta = FakeMetaRepository([])
    service, *_ = make_service(meta, ["手机数码"])

    assert asyncio.run(service.decide("f" * 64, approved=False)) is None


def test_list_review_records_filters_by_status():
    """审核清单只含 review 状态记录"""

    meta = FakeMetaRepository(
        [
            make_entity("1" * 64, "待审A"),
            make_entity("2" * 64, "已放行", status="active"),
            make_entity("3" * 64, "待审B"),
        ]
    )
    service, *_ = make_service(meta, ["手机数码"])

    names = [r.name for r in asyncio.run(service.list_review_records())]
    assert names == ["待审A", "待审B"]
