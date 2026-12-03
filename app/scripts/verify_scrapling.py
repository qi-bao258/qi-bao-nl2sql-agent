"""
Scrapling 引入前验证脚本（只读验证，不改采集器代码）

回答两个决定性问题（其余验证点依赖本脚本结果）：
  V1 基线复现：现有 httpx + 诚实 UA 抓京东商品页，确认被弹回拦截页（根因复现）
  V2 指纹伪装：Scrapling Fetcher(impersonate='chrome') 抓同一商品页，
     title 是否为真实商品页（决定整个引入方案成败）
  V3 robots 可达性：伪装指纹下能否拿到真实 robots 指令行（决定 fail-closed 是否解锁）
  V4 价格字段：成功抓到的 HTML 里是否存在价格痕迹（决定是否需要 StealthyFetcher）

运行：uv run python app/scripts/verify_scrapling.py
产物：logs/scrapling_verify/ 下留存响应 HTML 供人工比对
退出码：0 = V2/V3 至少 V2 通过；1 = V2 失败（方案否决）；2 = 脚本自身异常
合规说明：本脚本与采集器同口径——不带登录态、4 秒间隔、仅请求白名单域名的公开页面
"""

import asyncio
import re
import sys
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).parents[2]
SNAPSHOT_DIR = PROJECT_ROOT / "logs" / "scrapling_verify"

# 与 HttpFetcher（app/collector/fetcher.py）一致的诚实 UA 与头集合
HONEST_UA = "ShopkeeperAgent/1.0 (educational NL2SQL demo; contact: dev@example.invalid)"
HTTPX_HEADERS = {
    "User-Agent": HONEST_UA,
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# 京东验证目标（固定 SKU，来自 fixtures 既有采集清单）
JD_ITEM_URL = "https://item.jd.com/100012043978.html"
JD_ROBOTS_URL = "https://www.jd.com/robots.txt"

# 拦截页判定标记（与 parser.py:_JD_NON_ITEM_MARKERS 同口径）
_INTERCEPT_MARKERS = ("频控", "验证", "京东(jd.com)", "欢迎光临京东", "正品低价、品质保障")

# 请求间隔：遵守采集器限频口径（config 默认 4s），验证脚本只发 3 个请求
_REQUEST_INTERVAL = 4.0

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

# 京东价格常见痕迹：页内 JSON 变量、价格接口域名引用
_PRICE_MARKERS = ('"p":"', "jdPrice", "p.3.cn", "price.3.cn", "m-item.jd.com", "c.3.cn")


def _extract_title(html: str) -> str:
    """取页面 title 并压缩空白，供人工比对"""

    match = _TITLE_RE.search(html)
    if not match:
        return "(无 title)"
    return re.sub(r"\s+", " ", match.group(1)).strip()


def _is_intercepted(title: str) -> bool:
    return any(marker.lower() in title.lower() for marker in _INTERCEPT_MARKERS)


def _save_snapshot(name: str, text: str) -> Path:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SNAPSHOT_DIR / f"{name}.html"
    path.write_text(text[:200_000], encoding="utf-8", errors="replace")
    return path


async def check_v1_baseline() -> dict:
    """V1：httpx 诚实 UA 基线——复现「弹回拦截页」根因"""

    async with httpx.AsyncClient(headers=HTTPX_HEADERS, timeout=30.0, follow_redirects=True) as client:
        response = await client.get(JD_ITEM_URL)
    title = _extract_title(response.text)
    snapshot = _save_snapshot("v1_httpx_baseline", response.text)
    return {
        "name": "V1 基线复现（httpx 诚实 UA）",
        "status": response.status_code,
        "history": [str(r.status_code) for r in response.history],
        "title": title,
        "intercepted": _is_intercepted(title),
        "snapshot": str(snapshot),
    }


async def check_v2_scrapling_item() -> dict:
    """V2：Scrapling Fetcher TLS 指纹伪装抓商品页——方案成败判定"""

    from scrapling.fetchers import AsyncFetcher

    response = await AsyncFetcher.get(JD_ITEM_URL, impersonate="chrome", timeout=30)
    html = response.html_content if hasattr(response, "html_content") else str(response)
    title = _extract_title(html)
    snapshot = _save_snapshot("v2_scrapling_item", html)
    return {
        "name": "V2 指纹伪装（Scrapling chrome 指纹）",
        "status": getattr(response, "status", None),
        "history": [str(r.status) for r in getattr(response, "history", [])],
        "title": title,
        "intercepted": _is_intercepted(title),
        "snapshot": str(snapshot),
    }


async def check_v3_robots() -> dict:
    """V3：伪装指纹下 robots.txt 是否返回真实指令行"""

    from scrapling.fetchers import AsyncFetcher

    response = await AsyncFetcher.get(JD_ROBOTS_URL, impersonate="chrome", timeout=30)
    text = response.html_content if hasattr(response, "html_content") else str(response)
    looks_like_robots = bool(
        re.search(r"^\s*(user-agent|disallow|allow|sitemap)\s*:", text, re.IGNORECASE | re.MULTILINE)
    )
    snapshot = _save_snapshot("v3_scrapling_robots", text)
    return {
        "name": "V3 robots.txt 可达性",
        "status": getattr(response, "status", None),
        "looks_like_robots": looks_like_robots,
        "head": re.sub(r"\s+", " ", text[:200]),
        "snapshot": str(snapshot),
    }


def check_v4_price(html_path: Path) -> dict:
    """V4：商品页 HTML 里是否有价格痕迹（决定是否需要浏览器渲染）"""

    text = html_path.read_text(encoding="utf-8", errors="replace")
    hits = [marker for marker in _PRICE_MARKERS if marker in text]
    return {"name": "V4 价格字段痕迹", "markers_found": hits, "snapshot": str(html_path)}


async def main() -> int:
    print("=" * 72)
    print("Scrapling 引入前验证（京东 item 页 / robots.txt）")
    print("=" * 72)

    results: list[dict] = []

    print(f"\n[1/4] V1 基线：httpx 诚实 UA -> {JD_ITEM_URL}")
    results.append(await check_v1_baseline())
    await asyncio.sleep(_REQUEST_INTERVAL)

    print(f"[2/4] V2 指纹伪装：Scrapling Fetcher -> {JD_ITEM_URL}")
    try:
        results.append(await check_v2_scrapling_item())
    except Exception as exc:  # noqa: BLE001 - 验证脚本要看到完整异常才能定位
        print(f"  Scrapling 抓取异常：{type(exc).__name__}: {exc}")
        results.append({"name": "V2 指纹伪装", "error": f"{type(exc).__name__}: {exc}"})
    await asyncio.sleep(_REQUEST_INTERVAL)

    print(f"[3/4] V3 robots：Scrapling Fetcher -> {JD_ROBOTS_URL}")
    try:
        results.append(await check_v3_robots())
    except Exception as exc:  # noqa: BLE001
        print(f"  Scrapling 抓取异常：{type(exc).__name__}: {exc}")
        results.append({"name": "V3 robots", "error": f"{type(exc).__name__}: {exc}"})

    # V4 只在 V2 拿到非拦截页时才有意义
    v2 = next((r for r in results if r["name"].startswith("V2")), None)
    if v2 and not v2.get("error") and not v2.get("intercepted"):
        print("[4/4] V4 价格痕迹：检查 V2 快照")
        results.append(check_v4_price(Path(v2["snapshot"])))
    else:
        print("[4/4] V4 跳过：V2 未拿到真实商品页")

    # ---- 结果汇总 ----
    print("\n" + "=" * 72)
    print("验证结论")
    print("=" * 72)
    for result in results:
        print(f"\n-- {result['name']} --")
        for key, value in result.items():
            if key != "name":
                display = str(value)
                if len(display) > 160:
                    display = display[:160] + "…"
                print(f"  {key}: {display}")

    v1 = next((r for r in results if r["name"].startswith("V1")), {})
    v2_result = next((r for r in results if r["name"].startswith("V2")), {})
    v3 = next((r for r in results if r["name"].startswith("V3")), {})

    print("\n---- 判定 ----")
    v1_ok = v1.get("intercepted") is True
    print(f"根因复现（V1 被拦截）：{'是' if v1_ok else '否（基线行为与日志不符，需复查）'}")

    if v2_result.get("error"):
        print("指纹伪装（V2）：异常失败 -> 方案存疑，看上方异常详情")
        return 1
    if v2_result.get("intercepted"):
        print("指纹伪装（V2）：仍被拦截 -> 京东风控超过 TLS 层，方案否决")
        return 1
    print("指纹伪装（V2）：通过 -> 拿到真实商品页，引入方案成立")
    v3_ok = v3.get("looks_like_robots") is True
    print(f"robots 可达（V3）：{'真实指令行，fail-closed 可解锁' if v3_ok else '仍拿不到指令行，robots 环节需另行处理'}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(130)
