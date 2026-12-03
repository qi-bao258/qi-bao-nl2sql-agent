"""
商品详情页解析器

字段白名单制（设计文档 3.2）：解析器只提取这些字段——
商品名称 分类 品牌 规格属性 公开描述 价格区间 评价聚合摘要 别名 站点商品ID。
评价者身份 订单 地址等敏感字段根本没有对应的提取逻辑，
从代码结构上排除"采到再过滤"的路径。

解析目标为页面内嵌 JSON-LD（schema.org/Product），这是主流电商站点
公开的标准结构化数据，解析确定性强，不依赖易变的 HTML class。

结构校验熔断（优先级③）：解析前对 JSON-LD 节点做类型漂移检查——
字段存在但类型不符（如 price 变成 "N/A"、name 变成嵌套对象）说明
站点改版导致解析器按旧约定读出的全是垃圾，直接抛 ParseStructureError；
采集器按域名累计失败率，超阈值触发站点熔断。字段缺失（缺名称/缺ID）
不算结构漂移，仍产出记录交清洗层标 pending。

输出结构与 data/sample_products.json 一致，
可直接进入 M1 的清洗->去重->对齐->入库管道。
"""

import json
import re
from datetime import datetime, timezone

from app.core.log import logger


class ParseStructureError(Exception):
    """JSON-LD 节点结构漂移：字段存在但类型不符合解析约定"""


# JSON-LD 块匹配：只解析 type=application/ld+json 的 script
_LD_JSON_PATTERN = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
    re.DOTALL,
)

# 描述截断上限：与评价摘要压缩策略解耦，描述保留主干
_DESCRIPTION_MAX_LEN = 500


def _extract_products_from_jsonld(html: str) -> list[dict]:
    """从页面所有 JSON-LD 块里找出 @type=Product 的节点（含 @graph 嵌套）"""

    nodes: list[dict] = []
    for match in _LD_JSON_PATTERN.finditer(html):
        try:
            data = json.loads(match.group(1).strip())
        except json.JSONDecodeError:
            continue
        candidates = data.get("@graph", [data]) if isinstance(data, dict) else data
        if not isinstance(candidates, list):
            candidates = [candidates]
        for node in candidates:
            if isinstance(node, dict) and "Product" in str(node.get("@type", "")):
                nodes.append(node)
    return nodes


# ===== 京东（国内电商平台）HTML 兜底解析 =====
# 实测京东商品页不带 JSON-LD（且价格由接口异步加载），主路径解析不到
# 节点时按域名分发到京东 HTML 提取规则；其他域名维持原"无节点=None"行为。

_JD_DOMAIN_SUFFIX = "jd.com"
# 详情页 URL 形如 item.jd.com/100012043978.html，SKU 直接编码在路径里
_JD_ITEM_ID_PATTERN = re.compile(r"item\.jd\.com/(\d+)\.html")
# 京东商品标题形态「XXX【行情 报价 价格 评测】-京东」，去尾部标签段与平台后缀
_JD_TITLE_TAIL_PATTERN = re.compile(r"(\s*【[^】]*】)*\s*-?\s*京东(商城)?\s*$")
# 平台级页面（首页/频控页/验证页）标题特征：命中说明拿到的不是商品页
_JD_NON_ITEM_MARKERS = ("频控", "验证", "京东(jd.com)", "欢迎光临京东")
_META_CONTENT_PATTERN = re.compile(
    r'<meta[^>]+name=["\']description["\'][^>]*content=["\'](.*?)["\']'
    r"|<meta[^>]+content=[\"'](.*?)[\"'][^>]*name=[\"']description[\"']",
    re.DOTALL,
)


def _is_jd_domain(domain: str) -> bool:
    return domain == _JD_DOMAIN_SUFFIX or domain.endswith("." + _JD_DOMAIN_SUFFIX)


def _extract_meta_description(html: str) -> str:
    match = _META_CONTENT_PATTERN.search(html)
    if not match:
        return ""
    return (match.group(1) or match.group(2) or "").strip()


def _parse_jd_fallback(url: str, html: str, captured_at: str) -> dict:
    """京东商品页 HTML 兜底提取（无 JSON-LD 时的解析规则）

    可靠字段：SKU（URL 内编码）、名称（title 去平台后缀）、
    描述（meta description，可能被风控页污染故超长截断）。
    不可靠字段留空交清洗层标 pending：价格由接口异步加载、
    品类/品牌在参数区且需登录态才能看全，绝不臆造。
    """

    from app.collector.compliance import extract_domain

    match = _JD_ITEM_ID_PATTERN.search(url)
    product_id = match.group(1) if match else ""

    title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.DOTALL | re.IGNORECASE)
    title = title_match.group(1).strip() if title_match else ""
    name = _JD_TITLE_TAIL_PATTERN.sub("", title).strip()

    description = _extract_meta_description(html)
    if len(description) > _DESCRIPTION_MAX_LEN:
        description = description[:_DESCRIPTION_MAX_LEN]

    if not name or any(marker in title.lower() for marker in _JD_NON_ITEM_MARKERS):
        # 反爬拦截页/平台页的 title 清洗后残留平台标识，
        # 按结构漂移处理进熔断统计，绝不产出垃圾记录
        raise ParseStructureError(
            f"京东兜底解析失败: 页面疑似反爬拦截页（title={title!r}）"
        )

    return {
        "source_domain": extract_domain(url),
        "source_product_id": product_id,
        "source_url": url,
        "name": name,
        "category": "",
        "brand": "",
        "attributes": {},
        "description": description,
        "price_range": {},
        "review_summary": "",
        "aliases": [],
        "captured_at": captured_at,
    }


def _parse_price(node: dict) -> dict:
    """从 offers 提取价格区间，缺失或异常返回空 dict（价格是增强信息）"""

    offers = node.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    price_range = {}
    low = offers.get("lowPrice")
    high = offers.get("highPrice")
    single = offers.get("price")
    if low is not None and high is not None:
        price_range["min"] = low
        price_range["max"] = high
    elif single is not None:
        price_range["min"] = single
        price_range["max"] = single
    if price_range and offers.get("priceCurrency"):
        price_range["currency"] = offers["priceCurrency"]
    return price_range


def _parse_attributes(node: dict) -> dict:
    """additionalProperty -> 规格属性 dict（键白名单过滤在管道清洗层做）"""

    attributes = {}
    for prop in node.get("additionalProperty") or []:
        if isinstance(prop, dict) and prop.get("name"):
            attributes[str(prop["name"])] = str(prop.get("value", ""))
    return attributes


def _parse_review_summary(node: dict) -> str:
    """aggregateRating -> 评价聚合摘要（只采聚合统计，不采任何评价者信息）"""

    rating = node.get("aggregateRating") or {}
    if not isinstance(rating, dict) or not rating:
        return ""
    parts = []
    if rating.get("ratingValue"):
        parts.append(f"评分{rating['ratingValue']}")
    if rating.get("reviewCount"):
        parts.append(f"{rating['reviewCount']}条评价")
    if rating.get("bestRating") and rating.get("ratingValue"):
        ratio = float(rating["ratingValue"]) / float(rating["bestRating"]) * 100
        parts.append(f"好评率约{ratio:.0f}%")
    return "，".join(parts)


def _validate_node_structure(node: dict) -> list[str]:
    """JSON-LD 节点结构校验：字段存在但类型不符即结构漂移

    只做类型级检查，不做字段缺失检查——缺字段是数据质量问题
    （清洗层标 pending），类型漂移是站点改版信号（触发熔断统计）：
    - name 存在但不是字符串（变成嵌套对象/数组）
    - offers 存在但不是对象；price/lowPrice/highPrice 存在但转不成数值
    - additionalProperty / alternateName 存在但不是数组
    """

    errors: list[str] = []

    name = node.get("name")
    if name is not None and not isinstance(name, str):
        errors.append(f"name 类型漂移: {type(name).__name__}")

    offers = node.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None
    if offers is not None and not isinstance(offers, dict):
        errors.append(f"offers 类型漂移: {type(offers).__name__}")
    elif isinstance(offers, dict):
        for key in ("price", "lowPrice", "highPrice"):
            value = offers.get(key)
            if value is None:
                continue
            # bool 是 int 子类，显式排除避免 True 当成 1.0 混过校验
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                errors.append(f"offers.{key} 类型漂移: {type(value).__name__}")
                continue
            try:
                float(value)
            except (TypeError, ValueError):
                errors.append(f"offers.{key} 非数值: {value!r}")

    for key in ("additionalProperty", "alternateName"):
        value = node.get(key)
        if value is not None and not isinstance(value, list):
            errors.append(f"{key} 类型漂移: {type(value).__name__}")

    return errors


def parse_product_page(url: str, html: str) -> dict | None:
    """解析一个商品详情页，产出与样例数据同构的原始记录

    解析不到商品节点返回 None（由采集器记录为 skipped）；
    节点结构漂移抛 ParseStructureError（由采集器计入失败率，
    超阈值触发站点熔断）；缺字段不在此处兜底——清洗层会标 pending。
    """

    nodes = _extract_products_from_jsonld(html)
    if not nodes:
        # 京东商品页实测无 JSON-LD，走域名分发的 HTML 兜底解析
        from app.collector.compliance import extract_domain

        if _is_jd_domain(extract_domain(url)):
            logger.info(f"京东页面无 JSON-LD，走 HTML 兜底解析: {url}")
            return _parse_jd_fallback(url, html, datetime.now(timezone.utc).isoformat())
        logger.warning(f"页面未找到 JSON-LD Product 节点: {url}")
        return None

    node = nodes[0]
    errors = _validate_node_structure(node)
    if errors:
        raise ParseStructureError(
            f"JSON-LD 结构漂移: {'; '.join(errors)}"
        )

    from app.collector.compliance import extract_domain

    captured_at = datetime.now(timezone.utc).isoformat()
    description = str(node.get("description") or "")
    # 描述超长截断：详情页文案动辄数千字，进知识库前先收敛
    if len(description) > _DESCRIPTION_MAX_LEN:
        description = description[:_DESCRIPTION_MAX_LEN]

    return {
        "source_domain": extract_domain(url),
        "source_product_id": str(node.get("sku") or node.get("productID") or ""),
        "source_url": url,
        "name": str(node.get("name") or "").strip(),
        "category": str(node.get("category") or "").strip(),
        "brand": _parse_brand(node),
        "attributes": _parse_attributes(node),
        "description": description,
        "price_range": _parse_price(node),
        "review_summary": _parse_review_summary(node),
        "aliases": [str(a) for a in (node.get("alternateName") or [])],
        "captured_at": captured_at,
    }


def _parse_brand(node: dict) -> str:
    brand = node.get("brand")
    if isinstance(brand, dict):
        brand = brand.get("name")
    return str(brand or "").strip()
