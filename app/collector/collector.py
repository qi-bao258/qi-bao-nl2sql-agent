"""
商品采集编排

把合规校验 限速 退避 解析串成完整采集流程：
白名单 -> robots -> 日上限 -> manifest 断点 -> 限速 -> 抓取（429/503 退避）
-> 解析 -> 产出与样例数据同构的原始记录。

采集器只负责"拿到原始记录"，清洗 结构化 去重 对齐 入库
由 M1 的 ProductPipelineService 承接，两层通过 JSON 文件解耦，
可独立运行 独立重跑。
"""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from app.collector.compliance import (
    BackoffPolicy,
    ComplianceError,
    DomainWhitelist,
    PageBudget,
    RateLimiter,
    RobotsGuard,
    SiteCircuitBreaker,
    extract_domain,
)
from app.collector.fetcher import FetchError
from app.collector.manifest import Manifest
from app.collector.parser import ParseStructureError, parse_product_page
from app.core.log import logger

# 需要退避重试的服务端状态码
_BACKOFF_STATUS = {429, 503}


def _looks_like_robots(text: str) -> bool:
    """判断响应文本是否具备 robots.txt 基本形态

    部分站点（如京东）对非浏览器请求的 robots.txt 会 302 弹回首页
    或返回反爬验证页——这类 HTML 里没有任何 robots 指令行，若直接
    交给 RobotFileParser 解析会得到"全站允许"，绕过 fail-closed 语义。
    """

    for line in text.splitlines():
        stripped = line.strip().lower()
        if stripped.startswith(("user-agent:", "disallow:", "allow:", "sitemap:")):
            return True
    return False


class ProductCollector:
    """一次采集任务的编排器"""

    def __init__(self, config, fetcher, manifest: Manifest):
        self.config = config
        self.fetcher = fetcher
        self.manifest = manifest
        self.whitelist = DomainWhitelist(config.allowed_domains)
        self.robots = RobotsGuard(config.user_agent)
        self.budget = PageBudget(config.daily_max_pages)
        self.rate_limiter = RateLimiter(config.request_interval, config.interval_jitter)
        self.backoff = BackoffPolicy(
            config.backoff_initial, config.backoff_max_attempts
        )
        self.circuit_breaker = SiteCircuitBreaker()
        # 结构校验熔断：按域名累计解析成败，失败率超阈值触发站点熔断
        # domain -> {"attempts": n, "failures": m}
        self._parse_stats: dict[str, dict] = {}
        # robots 快照加载过一次就不再重复拉取（对应"快照留痕"）
        self._robots_loaded: set[str] = set()
        # 来源注册表：域名 -> (来源名, kind)；未登记域名按匿名来源统计
        # 兼容两种入参：SourceConfig（load_collector_config 产物）与 dict（测试直构）
        self._source_of: dict[str, tuple[str, str]] = {}
        self._disabled_domains: set[str] = set()
        for source in config.sources or []:
            name = source["name"] if isinstance(source, dict) else source.name
            kind = (
                source.get("kind", "crawl") if isinstance(source, dict) else source.kind
            )
            enabled = (
                source.get("enabled", True)
                if isinstance(source, dict)
                else source.enabled
            )
            domains = source["domains"] if isinstance(source, dict) else source.domains
            for domain in domains:
                self._source_of[domain] = (name, kind)
                if not enabled:
                    self._disabled_domains.add(domain)

    async def load_robots_snapshots(self):
        """启动时拉取全部目标站点的 robots.txt 快照"""

        for domain in sorted({extract_domain(url) for url in self.config.seed_urls}):
            if not domain:
                continue
            text = await self.fetcher.fetch_robots(domain)
            # 空文本 = 站点确实没有 robots.txt（合法语义：全站允许）；
            # 非空但无任何指令行 = 反爬拦截页伪装的 200 响应：
            # 不加载快照，让后续 robots.check 走"缺快照 fail-closed"拒绝采集
            if text.strip() and not _looks_like_robots(text):
                logger.warning(
                    f"robots 响应无指令行（疑似反爬拦截页），拒绝加载快照: {domain}"
                )
                continue
            fetched_at = datetime.now(timezone.utc).isoformat()
            self.robots.load(domain, text, fetched_at)
            self._robots_loaded.add(domain)
            logger.info(f"robots 快照已留痕: {domain} at {fetched_at}")

    async def collect(self) -> dict:
        """执行采集，返回 {products: [...], report: {...}}"""

        products: list[dict] = []
        report = {
            "fetched": 0,
            "resumed_from_manifest": 0,
            "skipped_robots": 0,
            "skipped_whitelist": 0,
            "skipped_source_disabled": 0,
            "skipped_not_found": 0,
            "skipped_no_product": 0,
            "skipped_structure": 0,
            "skipped_other": 0,
            "circuit_breaked": [],
        }
        # 分来源统计：每域名各自记成功/断点/跳过，供健康度与告警计算
        by_domain: dict[str, dict] = {}
        # 产出记录的来源域名计数，用于单源占比告警
        produced_by_domain: dict[str, int] = {}

        for url in self.config.seed_urls:
            domain = extract_domain(url)
            stats = by_domain.setdefault(
                domain, {"fetched": 0, "resumed": 0, "skipped": 0}
            )
            try:
                result = await self._collect_one(url)
            except ComplianceError as e:
                # 前置校验失败是策略性跳过，逐条留痕可审计
                reason = str(e)
                if "robots" in reason:
                    report["skipped_robots"] += 1
                else:
                    report["skipped_whitelist"] += 1
                stats["skipped"] += 1
                logger.warning(f"跳过采集: {reason}")
                continue
            # 非 dict 返回值都是跳过标记，逐类计数留痕
            if not isinstance(result, dict):
                if result == "not_found":
                    report["skipped_not_found"] += 1
                elif result == "no_product":
                    report["skipped_no_product"] += 1
                elif result == "structure_failed":
                    report["skipped_structure"] += 1
                elif result == "source_disabled":
                    report["skipped_source_disabled"] += 1
                else:
                    # circuit_breaked / fetch_failed 等其余标记统一计数
                    report["skipped_other"] += 1
                stats["skipped"] += 1
                continue
            if result.pop("resumed_from_manifest", False):
                report["resumed_from_manifest"] += 1
                stats["resumed"] += 1
            else:
                report["fetched"] += 1
                stats["fetched"] += 1
            products.append(result)
            if domain:
                produced_by_domain[domain] = produced_by_domain.get(domain, 0) + 1

        self.manifest.save()
        # 熔断站点列表回填进报告，供审计与验收比对
        report["circuit_breaked"] = sorted(self.circuit_breaker.tripped.keys())
        # 多数据源治理：分来源统计、健康度与单源占比告警
        report["by_domain"] = by_domain
        report["source_health"] = self._compute_source_health(by_domain)
        report["warnings"] = self._compute_warnings(produced_by_domain, by_domain)
        logger.info(f"采集完成：{report}，产出 {len(products)} 条原始记录")
        return {"products": products, "report": report}

    def _compute_source_health(self, by_domain: dict[str, dict]) -> dict[str, str]:
        """按注册表计算每个来源（域名）的健康度

        - disabled：来源在配置中停用
        - ok：本域有产出（抓取或断点回放）且无跳过
        - degraded：有产出但也有跳过
        - broken：全部 seed 跳过或被熔断，一条记录都没拿到
        """

        health: dict[str, str] = {}
        for domain, stats in by_domain.items():
            if domain in self._disabled_domains:
                health[domain] = "disabled"
            elif stats["skipped"] == 0:
                health[domain] = "ok"
            elif stats["fetched"] + stats["resumed"] > 0:
                health[domain] = "degraded"
            else:
                health[domain] = "broken"
        return health

    def _compute_warnings(
        self, produced_by_domain: dict[str, int], by_domain: dict[str, dict]
    ) -> list[str]:
        """多数据源风险告警：单源占比过高 / 登记来源颗粒无收

        告警只提示不阻断——采集本身可能因目标站故障临时失败，
        由人工根据告警决定补源或下线来源。
        """

        warnings: list[str] = []

        # 结构校验熔断：站点改版导致解析大面积失败，提示人工检查页面结构。
        # 放在总产出判断之前——熔断场景往往颗粒无收，不能被 early-return 吞掉
        for domain, reason in sorted(self.circuit_breaker.tripped.items()):
            if "结构" in reason:
                source_name = self._source_of.get(domain, (domain, ""))[0]
                warnings.append(
                    f"来源结构异常熔断：{source_name}({domain})（{reason}），"
                    f"请检查页面 JSON-LD 结构是否变更"
                )

        total = sum(produced_by_domain.values())
        if total == 0:
            return warnings

        # 单源占比告警：多源场景下单一条来源产出占比过高 = 单点依赖
        producing_domains = [d for d, n in produced_by_domain.items() if n > 0]
        if len(producing_domains) > 1:
            top_domain, top_count = max(
                produced_by_domain.items(), key=lambda kv: kv[1]
            )
            ratio = top_count / total
            if ratio >= self.config.single_source_alert_ratio:
                source_name = self._source_of.get(top_domain, (top_domain, ""))[0]
                warnings.append(
                    f"单一来源占比过高：{source_name}({top_domain}) "
                    f"{top_count}/{total} 条（{ratio:.0%}），建议补充数据源"
                )

        # 登记的启用来源本次颗粒无收：数据源可能已失效
        for domain in sorted(self._source_of):
            if domain in self._disabled_domains:
                continue
            if domain not in produced_by_domain and domain in by_domain:
                source_name = self._source_of[domain][0]
                warnings.append(
                    f"来源无产出：{source_name}({domain}) 本次抓取 0 条，请检查站点可用性"
                )
        return warnings

    async def _collect_one(self, url: str):
        """采集单个页面，返回原始记录 dict 或跳过标记

        返回值约定：dict=原始记录；字符串=跳过原因。
        """

        domain = self.whitelist.check(url)

        # 来源注册表停用开关：登记为 disabled 的来源直接跳过
        if domain in self._disabled_domains:
            return "source_disabled"

        if self.circuit_breaker.is_tripped(domain):
            return "circuit_breaked"

        # robots 校验：Disallow 路径永久排除
        self.robots.check(url)

        if not self.budget.allow(domain):
            self.circuit_breaker.trip(domain, "日上限到量")
            return "circuit_breaked"

        # 断点续爬：manifest 命中直接回放缓存记录，不发起网络请求
        if self.manifest.has(url):
            cached = self.manifest.get(url)
            if cached is None:
                return "no_product"
            cached["resumed_from_manifest"] = True
            return cached

        html = await self._fetch_with_backoff(url, domain)
        if html is None:
            return "fetch_failed"

        self.budget.consume(domain)
        try:
            record = parse_product_page(url, html)
        except ParseStructureError as e:
            # 结构漂移不写 manifest：站点修复后重跑应重新抓取，
            # 与 manifest"失败条目下次自动重试"语义一致
            logger.error(f"结构校验失败: {url} {e}")
            self._record_parse_result(domain, ok=False)
            return "structure_failed"
        # 解析结果连同状态一起进 manifest，重跑时按需回放
        self.manifest.mark(url, record=record)
        self._record_parse_result(domain, ok=True)
        if record is None:
            return "no_product"
        return record

    def _record_parse_result(self, domain: str, ok: bool):
        """按域名累计解析成败；失败率达到熔断阈值即停采该站点

        结构漂移通常是站点整体改版（模板级变更），逐页继续解析只会
        批量产出垃圾数据，因此在"样本数足够 + 失败率超阈值"时熔断。
        """

        stats = self._parse_stats.setdefault(domain, {"attempts": 0, "failures": 0})
        stats["attempts"] += 1
        if not ok:
            stats["failures"] += 1

        if (
            stats["attempts"] >= self.config.parser_break_min_attempts
            and stats["failures"] / stats["attempts"]
            >= self.config.parser_break_ratio
            and not self.circuit_breaker.is_tripped(domain)
        ):
            self.circuit_breaker.trip(
                domain,
                f"结构校验失败率过高 {stats['failures']}/{stats['attempts']}",
            )

    async def _fetch_with_backoff(self, url: str, domain: str) -> str | None:
        """带指数退避的抓取；重试耗尽触发站点熔断"""

        attempt = 0
        while True:
            await self.rate_limiter.wait()
            try:
                result = await self.fetcher.fetch(url)
            except FetchError as e:
                logger.error(f"抓取异常: {url} {e}")
                return None

            if result.status_code == 200:
                return result.text
            if result.status_code == 404:
                logger.warning(f"页面不存在: {url}")
                return "not_found"
            if result.status_code not in _BACKOFF_STATUS:
                logger.error(f"不可重试的状态码 {result.status_code}: {url}")
                return None

            attempt += 1
            delay = self.backoff.next_delay(attempt)
            if delay is None:
                self.circuit_breaker.trip(
                    domain, f"退避 {attempt} 次仍 {result.status_code}"
                )
                return None
            logger.warning(f"{result.status_code} 第 {attempt} 次退避 {delay}s: {url}")
            await asyncio.sleep(delay)


def build_output(records: dict, output_path: Path):
    """采集结果落盘：结构与样例数据一致，可直接喂 M1 管道"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(records, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info(f"采集结果已写入: {output_path}")


async def run_collection(
    config, fetcher, manifest_path: Path, output_path: Path
) -> dict:
    """组装一次完整采集并落盘，供脚本与测试复用"""

    collector = ProductCollector(config, fetcher, Manifest(manifest_path))
    await collector.load_robots_snapshots()
    result = await collector.collect()
    build_output(result, output_path)
    return result
