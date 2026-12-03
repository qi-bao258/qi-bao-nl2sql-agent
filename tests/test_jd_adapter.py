"""京东平台适配测试（爬取目标切换国内电商平台）

覆盖四块：
1. JD HTML 兜底解析：URL SKU 提取 / title 清洗 / meta description
2. 解析分发：京东无 JSON-LD 走兜底，有 JSON-LD 走主路径；其他域名行为不变
3. robots 快照防污染：WAF 弹回页伪装的 robots 响应按 fail-closed 拒绝
4. HttpFetcher 请求参数：中文内容协商头（UA 保持诚实）

全部离线运行（合成页面快照 + tmp_path），零网络依赖。
"""

import asyncio
from pathlib import Path

import pytest

from app.collector.collector import ProductCollector, _looks_like_robots
from app.collector.config import CollectorConfig
from app.collector.fetcher import FileFetcher, HttpFetcher
from app.collector.manifest import Manifest
from app.collector.parser import ParseStructureError, parse_product_page

UA = "shopkeeper-agent-research-bot/0.1 (+contact@example.com)"
JD_DOMAIN = "item.jd.com"

# 依据京东商品页公开结构合成的页面快照（无 JSON-LD，title 带 platform 后缀）
JD_ITEM_HTML = """
<!DOCTYPE html>
<html><head><meta charset="utf-8"/>
<title>小米 Redmi Note 14 Pro 5G 手机 晴雪蓝【行情 报价 价格 评测】-京东</title>
<meta name="description" content="小米 Redmi Note 14 Pro 5G 手机京东官方自营，正品保障。"/>
</head><body><div class="sku">占位</div></body></html>
"""


def make_config(tmp_path: Path, seed_urls: list[str]) -> CollectorConfig:
    return CollectorConfig(
        mode="fixtures",
        fixtures_dir=str(tmp_path),
        allowed_domains=[JD_DOMAIN],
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


@pytest.fixture
def jd_fixture_site(tmp_path: Path):
    # FileFetcher 会给 URL 路径追加 .html 作为文件名，真实京东 URL 自带 .html 后缀
    write_fixture(tmp_path, f"{JD_DOMAIN}/robots.txt", f"User-agent: {UA}\nAllow: /\n")
    write_fixture(tmp_path, f"{JD_DOMAIN}/100012043978.html.html", JD_ITEM_HTML)


# ===== 1. JD HTML 兜底解析 =====


def test_jd_fallback_extracts_sku_name_description(jd_fixture_site):
    url = f"https://{JD_DOMAIN}/100012043978.html"
    record = parse_product_page(url, JD_ITEM_HTML)

    # SKU 编码在 URL 路径里
    assert record["source_product_id"] == "100012043978"
    # title 清洗：去尾部【...】标签段与 -京东 平台后缀
    assert record["name"] == "小米 Redmi Note 14 Pro 5G 手机 晴雪蓝"
    # 描述来自 meta description，超长截断上限与其他平台一致
    assert record["description"] == (
        "小米 Redmi Note 14 Pro 5G 手机京东官方自营，正品保障。"
    )
    assert record["source_domain"] == JD_DOMAIN
    # 价格/品类/品牌在京东需要登录态或接口加载，留空交清洗层标 pending
    assert record["price_range"] == {}
    assert record["category"] == ""
    assert record["brand"] == ""


def test_jd_fallback_raises_on_challenge_page():
    """反爬拦截页没有商品 title：按结构漂移进熔断统计"""

    challenge = "<html><head><title>PC频控页 -京东商城</title></head></html>"
    with pytest.raises(ParseStructureError, match="title"):
        parse_product_page(f"https://{JD_DOMAIN}/100012043978.html", challenge)


# ===== 2. 解析分发 =====


def test_jd_page_with_jsonld_uses_primary_path(tmp_path):
    """京东页面若带 JSON-LD（未来站点改版），主路径优先于兜底解析"""

    ld = (
        '<script type="application/ld+json">'
        '{"@type":"Product","sku":"999","name":"JSON-LD 商品",'
        '"offers":{"price":"2999","priceCurrency":"CNY"}}'
        "</script>"
    )
    record = parse_product_page(f"https://{JD_DOMAIN}/999.html", ld)
    assert record["name"] == "JSON-LD 商品"
    assert float(record["price_range"]["min"]) == 2999


def test_non_jd_domain_without_jsonld_returns_none():
    """其他平台无 JSON-LD 维持原行为：返回 None（no_product）"""

    assert parse_product_page("https://mall.example.com/item/1003", "<html></html>") is None


def test_jd_fallback_flows_through_collector(jd_fixture_site, tmp_path):
    """端到端：京东快照页面 -> 采集器 -> 产出同构记录"""

    config = make_config(tmp_path, [f"https://{JD_DOMAIN}/100012043978.html"])
    collector = ProductCollector(
        config, FileFetcher(tmp_path), Manifest(tmp_path / "m.json")
    )

    async def run():
        await collector.load_robots_snapshots()
        return await collector.collect()

    result = asyncio.run(run())

    assert result["report"]["fetched"] == 1
    product = result["products"][0]
    assert product["name"] == "小米 Redmi Note 14 Pro 5G 手机 晴雪蓝"
    assert product["source_product_id"] == "100012043978"


# ===== 3. robots 快照防污染 =====


def test_looks_like_robots_accepts_valid_text():
    assert _looks_like_robots("User-agent: *\nDisallow: /private/\n")
    assert _looks_like_robots("Sitemap: https://x.com/sitemap.xml")


def test_looks_like_robots_rejects_html_bounce_page():
    """WAF 弹回的首页 HTML 没有指令行，不应被当成 robots"""

    bounce = "<html><head><title>京东(JD.COM)-正品低价</title></head></html>"
    assert not _looks_like_robots(bounce)
    assert not _looks_like_robots("")


def test_collector_fail_closed_when_robots_bounced(tmp_path):
    """robots 被反爬弹回 HTML 时：不加载快照，全部 seed 拒绝采集"""

    class BounceFetcher(FileFetcher):
        """模拟京东行为：robots.txt 302 弹回首页 HTML，商品页返回真实快照"""

        async def fetch_robots(self, domain: str) -> str:
            return "<html><head><title>京东(JD.COM)</title></head></html>"

    write_fixture(
        tmp_path, f"{JD_DOMAIN}/100012043978.html.html", JD_ITEM_HTML
    )
    config = make_config(tmp_path, [f"https://{JD_DOMAIN}/100012043978.html"])
    collector = ProductCollector(config, BounceFetcher(tmp_path), Manifest(tmp_path / "m.json"))

    async def run():
        await collector.load_robots_snapshots()
        return await collector.collect()

    result = asyncio.run(run())

    # fail-closed：缺快照的域名所有 seed 被拒绝（skipped_robots 计数）
    assert result["report"]["skipped_robots"] == 1
    assert result["report"]["fetched"] == 0
    assert result["products"] == []


# ===== 4. HttpFetcher 请求参数 =====


def test_http_fetcher_sends_chinese_content_headers():
    """内容协商头声明接受中文网页；UA 保持诚实爬虫标识"""

    fetcher = HttpFetcher(UA)
    headers = fetcher.client.headers
    assert headers["User-Agent"] == UA
    assert "zh-CN" in headers["Accept-Language"]
    assert "text/html" in headers["Accept"]
    # 合规底线：绝不携带 Cookie 登录态
    assert not fetcher.client.cookies
