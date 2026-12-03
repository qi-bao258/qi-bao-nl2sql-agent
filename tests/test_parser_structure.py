"""parser 结构校验熔断测试（优先级③）

覆盖三块：
1. 结构校验单元：类型漂移逐项检出，字段缺失不误伤
2. 采集编排集成：失败率超阈值熔断 / 未达阈值不熔断
3. manifest 语义：结构失败不落台账，重跑自动重试

全部离线运行（FileFetcher + tmp_path），零网络依赖。
"""

import asyncio
from pathlib import Path

import pytest

from app.collector.collector import run_collection
from app.collector.config import CollectorConfig
from app.collector.fetcher import FileFetcher
from app.collector.manifest import Manifest
from app.collector.parser import ParseStructureError, parse_product_page

UA = "shopkeeper-agent-research-bot/0.1 (+contact@example.com)"
DOMAIN = "test.example.com"


def make_config(tmp_path: Path, seed_urls: list[str]) -> CollectorConfig:
    """构建零等待的 fixtures 采集配置（测试不真实睡眠）"""

    return CollectorConfig(
        mode="fixtures",
        fixtures_dir=str(tmp_path),
        allowed_domains=[DOMAIN],
        user_agent=UA,
        request_interval=0,
        interval_jitter=0,
        backoff_initial=0,
        backoff_max_attempts=3,
        seed_urls=seed_urls,
    )


def write_fixture(tmp_path: Path, rel: str, content: str):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def product_html(**fields) -> str:
    """构造一个 JSON-LD Product 页面，字段可注入漂移值"""

    node = {
        "@context": "https://schema.org",
        "@type": "Product",
        "sku": "1",
        "name": "测试充电宝",
        "offers": {"price": "99", "priceCurrency": "CNY"},
    }
    node.update(fields)
    import json

    return (
        '<script type="application/ld+json">'
        + json.dumps(node, ensure_ascii=False)
        + "</script>"
    )


@pytest.fixture
def fixture_site(tmp_path: Path):
    write_fixture(
        tmp_path,
        f"{DOMAIN}/robots.txt",
        f"User-agent: {UA}\nAllow: /\n",
    )


# ===== 1. 结构校验单元 =====


def test_valid_node_passes_and_parses():
    html = product_html()
    record = parse_product_page("https://test.example.com/item/1", html)

    assert record is not None
    assert record["name"] == "测试充电宝"
    assert float(record["price_range"]["min"]) == 99


def test_price_non_numeric_raises():
    """price 变成非数值（如 'N/A'）= 结构漂移信号"""

    html = product_html(offers={"price": "N/A", "priceCurrency": "CNY"})
    with pytest.raises(ParseStructureError, match="price"):
        parse_product_page("https://test.example.com/item/1", html)


def test_price_container_type_raises():
    """price 变成嵌套对象 = 结构漂移信号"""

    html = product_html(offers={"price": {"amount": 99}})
    with pytest.raises(ParseStructureError, match="price"):
        parse_product_page("https://test.example.com/item/1", html)


def test_name_container_type_raises():
    """name 变成嵌套对象 = 结构漂移信号"""

    html = product_html(name={"zh": "测试充电宝"})
    with pytest.raises(ParseStructureError, match="name"):
        parse_product_page("https://test.example.com/item/1", html)


def test_additional_property_not_list_raises():
    """additionalProperty 变成对象 = 结构漂移信号"""

    html = product_html(additionalProperty={"容量": "20000mAh"})
    with pytest.raises(ParseStructureError, match="additionalProperty"):
        parse_product_page("https://test.example.com/item/1", html)


def test_alternate_name_not_list_raises():
    html = product_html(alternateName="充电宝")
    with pytest.raises(ParseStructureError, match="alternateName"):
        parse_product_page("https://test.example.com/item/1", html)


def test_missing_fields_do_not_raise():
    """缺字段是数据质量问题（清洗层标 pending），不算结构漂移"""

    html = product_html(name="", sku="")
    record = parse_product_page("https://test.example.com/item/1", html)

    assert record is not None
    assert record["name"] == ""
    assert record["source_product_id"] == ""


def test_error_lists_all_drifted_fields():
    """一次校验报告全部漂移字段，便于人工定位站点改版范围"""

    html = product_html(
        name={"x": 1}, additionalProperty={"a": 1}, alternateName="别名"
    )
    with pytest.raises(ParseStructureError) as exc_info:
        parse_product_page("https://test.example.com/item/1", html)

    message = str(exc_info.value)
    assert "name" in message
    assert "additionalProperty" in message
    assert "alternateName" in message


# ===== 2. 采集编排集成 =====


def seed_url(n: int) -> str:
    return f"https://{DOMAIN}/item/{n}"


def test_collector_trips_on_high_structure_failure_rate(tmp_path, fixture_site):
    """失败率达阈值后熔断：后续 URL 不再请求，报告与告警留痕"""

    for n in (1, 2, 3, 4):
        write_fixture(tmp_path, f"{DOMAIN}/item/{n}.html", product_html(sku=str(n)))
    # 三个页面价格全部漂移，第 3 次失败达到 min_attempts=3 且失败率 100% >= 0.5
    for n in (1, 2, 3):
        write_fixture(
            tmp_path,
            f"{DOMAIN}/item/{n}.html",
            product_html(sku=str(n), offers={"price": "N/A"}),
        )

    config = make_config(tmp_path, [seed_url(n) for n in (1, 2, 3, 4)])
    manifest_path = tmp_path / "manifest.json"
    result = asyncio.run(
        run_collection(config, FileFetcher(tmp_path), manifest_path, tmp_path / "o.json")
    )

    report = result["report"]
    assert report["fetched"] == 0
    assert report["skipped_structure"] == 3
    # 第 4 个 URL 在熔断后到达，走 circuit_breaked 分支
    assert report["skipped_other"] == 1
    assert DOMAIN in report["circuit_breaked"]
    # 熔断产生来源结构异常告警
    assert any("来源结构异常熔断" in w for w in report["warnings"])


def test_collector_no_trip_below_threshold(tmp_path, fixture_site):
    """失败率未达阈值不熔断：个别坏页只计数，其余正常产出"""

    for n in (1, 2, 3):
        write_fixture(tmp_path, f"{DOMAIN}/item/{n}.html", product_html(sku=str(n)))
    write_fixture(
        tmp_path,
        f"{DOMAIN}/item/1.html",
        product_html(sku="1", offers={"price": "N/A"}),
    )

    config = make_config(tmp_path, [seed_url(n) for n in (1, 2, 3)])
    result = asyncio.run(
        run_collection(
            config, FileFetcher(tmp_path), tmp_path / "manifest.json", tmp_path / "o.json"
        )
    )

    report = result["report"]
    assert report["skipped_structure"] == 1
    assert report["fetched"] == 2
    assert report["circuit_breaked"] == []


def test_collector_structure_failure_not_cached_in_manifest(tmp_path, fixture_site):
    """结构失败不写 manifest：重跑重新抓取，站点修复后自动恢复产出"""

    write_fixture(tmp_path, f"{DOMAIN}/item/1.html", product_html())
    config = make_config(tmp_path, [seed_url(1)])
    manifest_path = tmp_path / "manifest.json"

    # 第一轮：价格漂移，解析失败
    write_fixture(
        tmp_path,
        f"{DOMAIN}/item/1.html",
        product_html(offers={"price": "N/A"}),
    )
    first = asyncio.run(
        run_collection(config, FileFetcher(tmp_path), manifest_path, tmp_path / "o.json")
    )
    assert first["report"]["skipped_structure"] == 1
    # manifest 无该 URL 台账（失败条目下次自动重试）
    assert not Manifest(manifest_path).has(seed_url(1))

    # 第二轮：站点修复价格，重新抓取并正常产出
    write_fixture(tmp_path, f"{DOMAIN}/item/1.html", product_html())
    second = asyncio.run(
        run_collection(config, FileFetcher(tmp_path), manifest_path, tmp_path / "o.json")
    )
    assert second["report"]["fetched"] == 1
    assert second["products"][0]["name"] == "测试充电宝"


def test_collector_trip_respects_min_attempts(tmp_path, fixture_site):
    """样本数不足 min_attempts 时即使全失败也不熔断（防小样本误杀）"""

    for n in (1, 2):
        write_fixture(
            tmp_path,
            f"{DOMAIN}/item/{n}.html",
            product_html(sku=str(n), offers={"price": "N/A"}),
        )

    config = make_config(tmp_path, [seed_url(1), seed_url(2)])
    result = asyncio.run(
        run_collection(
            config, FileFetcher(tmp_path), tmp_path / "manifest.json", tmp_path / "o.json"
        )
    )

    # 2 次失败 < min_attempts=3，未触发熔断
    assert result["report"]["skipped_structure"] == 2
    assert result["report"]["circuit_breaked"] == []
