import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app.clients.lite_embeddings import LiteEmbeddings, lexical_vector
from app.core import lite_runtime as runtime
from app.entities.metric_info import MetricInfo
from app.entities.value_info import ValueInfo
from app.repositories.lite_values import rank
from app.repositories.mysql.meta.mappers.metric_info_mapper import MetricInfoMapper


def test_lite_ranking():
    rows = [
        ValueInfo(str(i), name, "brand")
        for i, name in enumerate(["华东", "华北", "北京", "上海", "示例品牌旗舰店"])
    ]
    assert rank("华东订单", rows, 0.6, 1)[0].value == "华东"
    assert rank("示例品牌", rows, 0.6, 1)[0].value == "示例品牌旗舰店"
    assert not rank("其他", rows, 0.6, 1)


def test_embedding_modes(monkeypatch):
    local = LiteEmbeddings("offline", "")
    assert asyncio.run(local.aembed_query("渠道")) == lexical_vector("渠道")
    remote = LiteEmbeddings("test-model", "demo-key", 2)
    assert local.namespace != remote.namespace
    assert LiteEmbeddings("test-model", "another-key", 2).namespace == remote.namespace
    assert LiteEmbeddings("test-model", "demo-key", 3).namespace != remote.namespace

    async def fake(self, url, **kwargs):
        assert url.endswith("/embeddings")
        assert kwargs["headers"]["Authorization"] == "Bearer demo-key"
        size = len(kwargs["json"]["input"])
        assert size <= 8
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": i, "embedding": [i, 0]} for i in reversed(range(size))
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake)
    assert asyncio.run(remote.aembed_documents(["x"] * 9)) == [
        [i, 0] for i in range(8)
    ] + [[0, 0]]
    with pytest.raises(ValueError):
        asyncio.run(LiteEmbeddings("test-model", "demo-key", 3).aembed_query("a"))


def test_metric_projection():
    metric = MetricInfo("a", "b", "d", [], [], sql_expr="COUNT(*)")
    assert MetricInfoMapper.to_model(metric).id == "a"


def test_daily_limits(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "directory", lambda: tmp_path / "models")
    monkeypatch.setattr(runtime, "LIMIT", 1)
    runtime.reserve(runtime.today(), "tom")
    with pytest.raises(HTTPException) as exc:
        runtime.reserve(runtime.today(), "tom")
    assert exc.value.status_code == 429
    runtime.reserve(runtime.today(), "mary")
    assert len(runtime.usage_report()["rows"]) == 2


def test_lite_admission(monkeypatch, tmp_path):
    async def verify(user):
        return user

    monkeypatch.setattr(runtime, "LITE", True)
    monkeypatch.setattr(runtime, "PENDING", 0)
    monkeypatch.setattr(runtime, "directory", lambda: tmp_path / "models")
    monkeypatch.setattr(runtime, "slots", asyncio.Semaphore(1))
    monkeypatch.setattr(runtime, "get_current_user", verify)
    monkeypatch.setattr(runtime, "load_models", lambda: SimpleNamespace(key="demo"))

    async def run():
        user = SimpleNamespace(username="sam")
        first = runtime.query_budget(user)
        counter = await anext(first)
        counter.calls = 3
        counter.reported = 2
        counter.tokens = 42
        with pytest.raises(HTTPException):
            await anext(runtime.query_budget(user))
        await first.aclose()
        assert not runtime.slots.locked()
        assert runtime.usage_report()["rows"][0]["tokens"] == 42

    asyncio.run(run())


def test_throttle_window(monkeypatch):
    monkeypatch.setattr(runtime.time, "monotonic", lambda: 100)
    assert runtime.throttle("sample", 1, 60)
    assert not runtime.throttle("sample", 1, 60)
    monkeypatch.setattr(runtime.time, "monotonic", lambda: 161)
    assert runtime.throttle("sample", 1, 60)
