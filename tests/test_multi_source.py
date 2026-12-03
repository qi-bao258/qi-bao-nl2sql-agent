"""
多数据源治理测试

覆盖来源注册表与作业内治理逻辑：
- 配置校验：域名跨来源重复必须报错；kind 非法必须报错
- 停用开关：disabled 来源的 seed 直接跳过（source_disabled）
- 分来源统计 by_domain 与健康度 ok/broken/disabled
- 单源占比告警：多源场景单一条来源占比超阈值
- 来源无产出告警：登记的启用来源颗粒无收
"""

import asyncio
import textwrap
from pathlib import Path

import pytest

from app.collector.collector import run_collection
from app.collector.config import CollectorConfig, load_collector_config
from app.collector.fetcher import FileFetcher

UA = "shopkeeper-agent-research-bot/0.1 (+contact@example.com)"

PRODUCT_LD_TEMPLATE = """
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Product", "sku": "%s",
 "name": "测试商品%s", "category": "手机数码", "brand": {"name": "TestBrand"},
 "description": "测试描述", "offers": {"price": "99", "priceCurrency": "CNY"}}
</script>
"""


# ===== 配置校验 =====


def write_collector_yaml(tmp_path: Path, sources_block: str) -> Path:
    path = tmp_path / "collector_config.yaml"
    # sources 块单独缩进后拼接：放进外层 dedent 模板会被剥掉缩进落到顶层
    indented = textwrap.indent(textwrap.dedent(sources_block), "  ")
    base = textwrap.dedent(
        f"""
        collector:
          mode: fixtures
          fixtures_dir: data/fixtures
          allowed_domains:
            - a.example.com
            - b.example.com
          user_agent: "{UA}"
          seed_urls: []
        """
    ).lstrip()
    path.write_text(base + indented + "\n", encoding="utf-8")
    return path


def test_config_rejects_duplicate_domain_across_sources(tmp_path):
    """一个域名同时登记在两个来源必须拒绝加载"""

    path = write_collector_yaml(
        tmp_path,
        textwrap.dedent(
            """
            sources:
              - name: 来源A
                domains: [a.example.com]
                kind: crawl
                enabled: true
              - name: 来源B
                domains: [a.example.com]
                kind: crawl
                enabled: true
            """
        ),
    )
    with pytest.raises(ValueError, match="只能归属一个来源"):
        load_collector_config(str(path))


def test_config_rejects_invalid_kind(tmp_path):
    """kind 只允许 crawl / authorized"""

    path = write_collector_yaml(
        tmp_path,
        textwrap.dedent(
            """
            sources:
              - name: 来源A
                domains: [a.example.com]
                kind: hacker
                enabled: true
            """
        ),
    )
    with pytest.raises(ValueError, match="kind"):
        load_collector_config(str(path))


def test_config_accepts_authorized_source(tmp_path):
    """授权源（authorized）是合法 kind，加载通过"""

    path = write_collector_yaml(
        tmp_path,
        textwrap.dedent(
            """
            sources:
              - name: 官方开放平台
                domains: [a.example.com]
                kind: authorized
                enabled: true
            """
        ),
    )
    config = load_collector_config(str(path))
    assert config.sources[0].kind == "authorized"


# ===== 采集编排：停用 / 统计 / 健康度 / 告警 =====


def make_config(
    tmp_path: Path, seed_urls: list[str], sources: list, alert_ratio: float = 0.8
) -> CollectorConfig:
    return CollectorConfig(
        mode="fixtures",
        fixtures_dir=str(tmp_path),
        allowed_domains=["alpha.example.com", "beta.example.com"],
        user_agent=UA,
        request_interval=0,
        interval_jitter=0,
        backoff_initial=0,
        backoff_max_attempts=3,
        seed_urls=seed_urls,
        sources=sources,
        single_source_alert_ratio=alert_ratio,
    )


def write_product_fixture(tmp_path: Path, domain: str, pid: str):
    path = tmp_path / domain / f"item/{pid}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PRODUCT_LD_TEMPLATE % (pid, pid), encoding="utf-8")


def test_disabled_source_skips_seeds(tmp_path):
    """停用来源的 seed 直接跳过，不发起抓取也不留 manifest 记录"""

    for pid in ("1", "2"):
        write_product_fixture(tmp_path, "alpha.example.com", pid)
    config = make_config(
        tmp_path,
        [
            "https://alpha.example.com/item/1",
            "https://alpha.example.com/item/2",
        ],
        sources=[
            {
                "name": "Alpha商城",
                "domains": ["alpha.example.com"],
                "kind": "crawl",
                "enabled": False,
            }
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

    report = result["report"]
    assert report["skipped_source_disabled"] == 2
    assert result["products"] == []
    assert report["source_health"]["alpha.example.com"] == "disabled"


def test_by_domain_stats_and_health(tmp_path):
    """两源各产出一条：by_domain 各自计数，健康度均 ok，无告警"""

    write_product_fixture(tmp_path, "alpha.example.com", "1")
    write_product_fixture(tmp_path, "beta.example.com", "2")
    config = make_config(
        tmp_path,
        [
            "https://alpha.example.com/item/1",
            "https://beta.example.com/item/2",
        ],
        sources=[
            {"name": "Alpha商城", "domains": ["alpha.example.com"], "kind": "crawl"},
            {"name": "Beta集市", "domains": ["beta.example.com"], "kind": "crawl"},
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

    report = result["report"]
    assert report["by_domain"]["alpha.example.com"]["fetched"] == 1
    assert report["by_domain"]["beta.example.com"]["fetched"] == 1
    assert report["source_health"]["alpha.example.com"] == "ok"
    assert report["source_health"]["beta.example.com"] == "ok"
    assert report["warnings"] == []


def test_single_source_coverage_warning(tmp_path):
    """两源产出一多一少且占比超阈值：触发单源占比告警"""

    for pid in ("1", "2", "3", "4"):
        write_product_fixture(tmp_path, "alpha.example.com", pid)
    write_product_fixture(tmp_path, "beta.example.com", "9")
    config = make_config(
        tmp_path,
        [
            "https://alpha.example.com/item/1",
            "https://alpha.example.com/item/2",
            "https://alpha.example.com/item/3",
            "https://alpha.example.com/item/4",
            "https://beta.example.com/item/9",
        ],
        sources=[
            {"name": "Alpha商城", "domains": ["alpha.example.com"], "kind": "crawl"},
            {"name": "Beta集市", "domains": ["beta.example.com"], "kind": "crawl"},
        ],
        alert_ratio=0.8,
    )
    result = asyncio.run(
        run_collection(
            config,
            FileFetcher(tmp_path),
            tmp_path / "manifest.json",
            tmp_path / "out.json",
        )
    )

    warnings = result["report"]["warnings"]
    assert len(warnings) == 1
    assert "Alpha商城" in warnings[0] and "占比" in warnings[0]


def test_zero_production_source_warning(tmp_path):
    """登记的启用来源本次颗粒无收：健康度 broken 且告警"""

    write_product_fixture(tmp_path, "alpha.example.com", "1")
    # beta 域没有任何 fixture：全部 404 跳过
    config = make_config(
        tmp_path,
        [
            "https://alpha.example.com/item/1",
            "https://beta.example.com/item/2",
        ],
        sources=[
            {"name": "Alpha商城", "domains": ["alpha.example.com"], "kind": "crawl"},
            {"name": "Beta集市", "domains": ["beta.example.com"], "kind": "crawl"},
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

    report = result["report"]
    assert report["source_health"]["beta.example.com"] == "broken"
    assert any("Beta集市" in w and "无产出" in w for w in report["warnings"])
    # 单源场景（只剩 alpha 有产出）不触发占比告警
    assert not any("占比" in w for w in report["warnings"])


def test_disabled_source_never_warns_for_zero_production(tmp_path):
    """停用来源不触发无产出告警（是主动停用不是故障）"""

    write_product_fixture(tmp_path, "alpha.example.com", "1")
    config = make_config(
        tmp_path,
        [
            "https://alpha.example.com/item/1",
            "https://beta.example.com/item/2",
        ],
        sources=[
            {"name": "Alpha商城", "domains": ["alpha.example.com"], "kind": "crawl"},
            {
                "name": "Beta集市",
                "domains": ["beta.example.com"],
                "kind": "crawl",
                "enabled": False,
            },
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

    assert result["report"]["warnings"] == []
    assert result["report"]["source_health"]["beta.example.com"] == "disabled"
