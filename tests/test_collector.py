"""
采集器测试（M2）

覆盖三块：
1. 合规控制单元：白名单 robots 日上限 退避序列
2. 采集编排集成：退避重试 熔断 断点续爬回放
3. 样例数据管道端到端：仓库自带 fixtures -> 采集 -> M1 清洗函数可消费

全部离线运行（FileFetcher + tmp_path），零网络依赖。
"""

import asyncio
import json
from pathlib import Path

import pytest

from app.collector.collector import ProductCollector, run_collection
from app.collector.compliance import (
    BackoffPolicy,
    ComplianceError,
    DomainWhitelist,
    PageBudget,
    RobotsGuard,
)
from app.collector.config import CollectorConfig
from app.collector.fetcher import FileFetcher
from app.collector.manifest import Manifest
from app.collector.parser import parse_product_page

UA = "shopkeeper-agent-research-bot/0.1 (+contact@example.com)"


# ===== 1. 合规控制单元 =====


def test_domain_whitelist_rejects_outside_domain():
    whitelist = DomainWhitelist(["mall.example.com"])

    assert whitelist.check("https://mall.example.com/item/1") == "mall.example.com"
    with pytest.raises(ComplianceError):
        whitelist.check("https://evil.example.org/item/1")
    with pytest.raises(ComplianceError):
        whitelist.check("not a url")


def test_robots_guard_blocks_disallowed_path():
    guard = RobotsGuard(UA)
    guard.load(
        "mall.example.com",
        "User-agent: shopkeeper-agent-research-bot\nDisallow: /private/\n",
        "2026-11-28T00:00:00+00:00",
    )

    assert guard.check("https://mall.example.com/item/1")
    with pytest.raises(ComplianceError, match="robots"):
        guard.check("https://mall.example.com/private/secret")


def test_robots_guard_fails_closed_without_snapshot():
    """未加载快照的域名按拒绝处理（fail-closed）"""

    guard = RobotsGuard(UA)
    with pytest.raises(ComplianceError, match="快照"):
        guard.check("https://unknown.example.com/item/1")


def test_page_budget_caps_daily_pages():
    budget = PageBudget(max_pages=2)
    domain = "mall.example.com"

    assert budget.allow(domain)
    budget.consume(domain)
    budget.consume(domain)
    assert not budget.allow(domain)
    assert budget.used(domain) == 2


def test_backoff_policy_doubles_and_breaks():
    policy = BackoffPolicy(initial=30, max_attempts=3)

    assert policy.next_delay(1) == 30.0
    assert policy.next_delay(2) == 60.0
    # 第 3 次仍在尝试上限内不再等待？不：max_attempts=3 表示最多重试 3 次，
    # 第 3 次 attempt>=max_attempts 返回 None 触发熔断
    assert policy.next_delay(3) is None


# ===== 2. 采集编排集成 =====


def make_config(tmp_path: Path, seed_urls: list[str]) -> CollectorConfig:
    """构建零等待的 fixtures 采集配置（测试不真实睡眠）"""

    return CollectorConfig(
        mode="fixtures",
        fixtures_dir=str(tmp_path),
        allowed_domains=["test.example.com"],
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


PRODUCT_LD = """
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Product", "sku": "9",
 "name": "测试充电宝", "category": "手机数码", "brand": {"name": "TestBrand"},
 "description": "测试描述", "offers": {"price": "99", "priceCurrency": "CNY"}}
</script>
"""


@pytest.fixture
def fixture_site(tmp_path: Path):
    """搭建一个最小 fixture 站点：robots + 一个商品页"""

    write_fixture(
        tmp_path,
        "test.example.com/robots.txt",
        "User-agent: shopkeeper-agent-research-bot\nDisallow: /private/\n",
    )
    write_fixture(tmp_path, "test.example.com/item/9.html", PRODUCT_LD)


def test_collector_fetches_and_parses(tmp_path: Path, fixture_site):
    config = make_config(tmp_path, ["https://test.example.com/item/9"])
    result = asyncio.run(
        run_collection(
            config,
            FileFetcher(tmp_path),
            tmp_path / "manifest.json",
            tmp_path / "out.json",
        )
    )

    assert result["report"]["fetched"] == 1
    record = result["products"][0]
    assert record["name"] == "测试充电宝"
    assert record["source_product_id"] == "9"
    # 价格区间保持采集原始形态（字符串），类型标准化由 M1 清洗层负责
    assert float(record["price_range"]["min"]) == 99
    # 落盘文件可被 JSON 消费
    saved = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert len(saved["products"]) == 1


def test_collector_resumes_from_manifest_without_refetch(tmp_path: Path, fixture_site):
    """断点续爬：第二次运行不重新抓取，但输出仍含全部记录"""

    config = make_config(tmp_path, ["https://test.example.com/item/9"])
    manifest_path = tmp_path / "manifest.json"
    out_path = tmp_path / "out.json"

    first = asyncio.run(
        run_collection(config, FileFetcher(tmp_path), manifest_path, out_path)
    )
    assert first["report"]["fetched"] == 1

    # 换成必然 404 的 fetcher，若发生真实抓取会拿到 not_found
    second = asyncio.run(
        run_collection(config, FileFetcher(tmp_path / "empty"), manifest_path, out_path)
    )
    assert second["report"]["resumed_from_manifest"] == 1
    assert second["report"]["fetched"] == 0
    # 重跑输出仍完整回放，而不是只剩增量
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(saved["products"]) == 1


def test_collector_backoff_then_circuit_break(tmp_path: Path, fixture_site):
    """429 连续退避耗尽后当日熔断该站点"""

    config = make_config(tmp_path, ["https://test.example.com/item/9"])
    fetcher = FileFetcher(
        tmp_path, status_overrides={"https://test.example.com/item/9": 429}
    )
    result = asyncio.run(
        run_collection(
            config, fetcher, tmp_path / "manifest.json", tmp_path / "out.json"
        )
    )

    # 退避耗尽：本次未产出，且站点进入熔断集合
    assert result["report"]["fetched"] == 0
    assert result["report"]["skipped_other"] == 1
    assert "test.example.com" in result["report"]["circuit_breaked"]


def test_collector_backoff_recovers_on_retry(tmp_path: Path, fixture_site):
    """429 一次后退避重试成功，页面正常采集"""

    fetcher = FileFetcher(tmp_path)
    config = make_config(tmp_path, ["https://test.example.com/item/9"])

    collector = ProductCollector(config, fetcher, Manifest(tmp_path / "manifest.json"))

    # 状态码只在第一次请求返回 429，后续恢复 200
    calls = {"n": 0}
    original_fetch = fetcher.fetch

    async def flaky_fetch(url: str):
        calls["n"] += 1
        if calls["n"] == 1:
            from app.collector.fetcher import FetchResult

            return FetchResult(url=url, status_code=429)
        return await original_fetch(url)

    fetcher.fetch = flaky_fetch

    async def run():
        await collector.load_robots_snapshots()
        return await collector.collect()

    result = asyncio.run(run())
    assert calls["n"] == 2
    assert result["report"]["fetched"] == 1


def test_collector_blocks_whitelist_and_robots(tmp_path: Path):
    """白名单外与 robots 禁止路径都在请求前被拦截"""

    write_fixture(
        tmp_path,
        "test.example.com/robots.txt",
        "User-agent: shopkeeper-agent-research-bot\nDisallow: /item/\n",
    )
    config = make_config(
        tmp_path,
        [
            "https://outside.example.com/item/1",
            "https://test.example.com/item/9",
        ],
    )
    result = asyncio.run(
        run_collection(
            config,
            FileFetcher(tmp_path),
            tmp_path / "manifest.json",
            tmp_path / "out.json",
        )
    )

    assert result["report"]["skipped_whitelist"] == 1
    assert result["report"]["skipped_robots"] == 1
    assert result["report"]["fetched"] == 0


def test_collector_daily_budget_trips_circuit(tmp_path: Path, fixture_site):
    """日上限到量后熔断，剩余 URL 不再请求"""

    config = make_config(tmp_path, ["https://test.example.com/item/9"])
    config.daily_max_pages = 0

    result = asyncio.run(
        run_collection(
            config,
            FileFetcher(tmp_path),
            tmp_path / "manifest.json",
            tmp_path / "out.json",
        )
    )
    assert result["report"]["fetched"] == 0
    assert "test.example.com" in result["report"]["circuit_breaked"]


# ===== 3. 页面解析与样例数据管道 =====


def test_parser_extracts_product_fields():
    html = Path("data/fixtures/mall.example.com/item/1001.html").read_text(
        encoding="utf-8"
    )
    record = parse_product_page("https://mall.example.com/item/1001", html)

    assert record["name"] == "Anker 安克移动电源 20000mAh 快充版"
    assert record["brand"] == "Anker"
    assert record["category"] == "手机数码"
    assert record["source_product_id"] == "1001"
    # 采集输出保持 JSON-LD 原始字符串，经 M1 清洗层标准化后得到数值区间
    from app.pipeline.cleaner import normalize_price_range

    normalized = normalize_price_range(record["price_range"], record["captured_at"])
    assert normalized == {
        "min": 129,
        "max": 199,
        "currency": "CNY",
        "captured_at": record["captured_at"],
    }
    assert record["attributes"]["容量"] == "20000mAh"
    assert "充电宝" in record["aliases"]
    # 评价摘要来自聚合统计，不含任何评价者身份信息
    assert "评分4.8" in record["review_summary"]
    assert "12345条评价" in record["review_summary"]


def test_parser_returns_none_without_jsonld():
    html = Path("data/fixtures/mall.example.com/item/1003.html").read_text(
        encoding="utf-8"
    )
    assert parse_product_page("https://mall.example.com/item/1003", html) is None


def test_sample_pipeline_end_to_end(tmp_path: Path):
    """端到端：仓库 fixtures -> 采集 -> M1 清洗 去重函数可消费"""

    from app.pipeline.cleaner import clean_description
    from app.pipeline.dedup import compute_fingerprint

    config = make_config(tmp_path, [])  # fixtures_dir 需指向仓库 fixtures
    config.fixtures_dir = "data/fixtures"
    config.allowed_domains = ["mall.example.com", "shop.example.com"]
    config.seed_urls = [
        "https://mall.example.com/item/1001",
        "https://mall.example.com/item/1002",
        "https://mall.example.com/item/1003",
        "https://mall.example.com/item/1004",
        "https://shop.example.com/product/2001",
        "https://shop.example.com/product/2002",
    ]

    result = asyncio.run(
        run_collection(
            config,
            FileFetcher("data/fixtures"),
            tmp_path / "m.json",
            tmp_path / "o.json",
        )
    )
    assert result["report"]["fetched"] == 5
    assert result["report"]["skipped_no_product"] == 1

    # 产出记录可直接进入 M1 清洗函数：PII 二次过滤在清洗层生效
    target = [p for p in result["products"] if p.get("source_product_id") == "1001"][0]
    cleaned = clean_description(target["description"])
    assert "[已脱敏]" in cleaned
    assert "13812345678" not in cleaned

    # 指纹可正常计算，与样例数据管道契约一致
    assert compute_fingerprint(target["brand"], target["name"])
