"""
采集合规控制

对应设计文档第三节的三项前置校验与频率控制，全部规则集中在这里，
采集编排层只调用不实现，保证"合规策略"与"抓取动作"分离：

- 域名白名单：白名单外一律拒绝（第一道闸）
- robots.txt：启动时拉取并解析，Disallow 路径永久排除
- 诚实 UA：本模块只提供标识常量，由 fetcher 注入请求头
- 限速：全局单并发 + 间隔抖动
- 日上限：单站点到量即停
- 退避：429/503 指数退避，连续失败当日熔断
"""

import asyncio
import random
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from app.core.log import logger


class ComplianceError(Exception):
    """采集前置校验失败（白名单/robots 拒绝）"""


def extract_domain(url: str) -> str:
    """从 URL 提取小写域名，非法 URL 返回空串"""

    try:
        netloc = urlsplit(url.strip()).netloc.lower()
    except ValueError:
        return ""
    # 去掉端口与认证信息，只留主机名
    host = netloc.split("@")[-1].split(":")[0]
    return host


class DomainWhitelist:
    """域名白名单：采集前置第一道闸，白名单外一律 ComplianceError"""

    def __init__(self, allowed_domains: list[str]):
        self.allowed = {d.lower().strip() for d in allowed_domains if d.strip()}

    def check(self, url: str):
        """校验 URL 是否在白名单内，不在则抛 ComplianceError"""

        domain = extract_domain(url)
        if not domain:
            raise ComplianceError(f"无法解析域名，拒绝采集: {url}")
        if domain not in self.allowed:
            raise ComplianceError(f"域名不在白名单内，拒绝采集: {domain}")
        return domain


class RobotsGuard:
    """robots.txt 校验：Disallow 路径永久排除

    robots 内容在启动时拉取一次并缓存（对应设计文档"快照"语义），
    fixtures 模式可直接注入文本，便于离线测试与留痕。
    """

    def __init__(self, user_agent: str):
        self.user_agent = user_agent
        # domain -> (parser, fetched_at)
        self._snapshots: dict[str, tuple[RobotFileParser, str]] = {}

    def load(self, domain: str, robots_text: str, fetched_at: str):
        """注入某个域名的 robots 快照（http 模式由采集器负责拉取）"""

        parser = RobotFileParser()
        # parse 接受按行拆分的文本，空文本视为全站允许
        parser.parse(robots_text.splitlines() if robots_text else [])
        self._snapshots[domain] = (parser, fetched_at)

    def check(self, url: str):
        """校验 URL 是否被 robots 允许，拒绝则抛 ComplianceError

        未加载过快照的域名按拒绝处理（fail-closed：宁可漏采不可违规）。
        """

        domain = extract_domain(url)
        if domain not in self._snapshots:
            raise ComplianceError(f"缺少 robots 快照，拒绝采集: {domain}")
        parser, fetched_at = self._snapshots[domain]
        if not parser.can_fetch(self.user_agent, url):
            raise ComplianceError(f"robots 禁止采集该路径: {url}")
        return (domain, fetched_at)


@dataclass
class PageBudget:
    """单站点页面预算：到量即停（对应"日上限"）"""

    max_pages: int
    # domain -> 已抓页数
    _counters: dict = field(default_factory=dict)

    def allow(self, domain: str) -> bool:
        return self._counters.get(domain, 0) < self.max_pages

    def consume(self, domain: str):
        self._counters[domain] = self._counters.get(domain, 0) + 1

    def used(self, domain: str) -> int:
        return self._counters.get(domain, 0)


class RateLimiter:
    """全局限速器：采集器天然单并发，这里只负责间隔 + 抖动"""

    def __init__(self, interval: float, jitter: float):
        self.interval = max(interval, 0.0)
        self.jitter = max(jitter, 0.0)
        self._last_request_at: float | None = None

    async def wait(self):
        """阻塞到下一次请求允许发出的时刻"""

        if self._last_request_at is not None:
            elapsed = time.monotonic() - self._last_request_at
            remaining = self.interval - elapsed
            if remaining > 0:
                await asyncio.sleep(remaining)
        if self.jitter > 0:
            await asyncio.sleep(random.uniform(0, self.jitter))
        self._last_request_at = time.monotonic()


@dataclass
class BackoffPolicy:
    """429/503 指数退避策略：只计算等待时长，睡眠由采集编排驱动

    initial=30 时延迟序列为 30 60 120...；attempts 用尽返回 None
    表示当日熔断。
    """

    initial: int
    max_attempts: int

    def next_delay(self, attempt: int) -> float | None:
        """attempt 从 1 开始计数；超出上限返回 None 触发熔断"""

        if attempt >= self.max_attempts:
            return None
        return float(self.initial) * (2 ** (attempt - 1))


@dataclass
class SiteCircuitBreaker:
    """站点级熔断：退避次数用尽后当日不再请求该站点"""

    # domain -> 熔断原因
    tripped: dict = field(default_factory=dict)

    def is_tripped(self, domain: str) -> bool:
        return domain in self.tripped

    def trip(self, domain: str, reason: str):
        if domain not in self.tripped:
            logger.warning(f"站点熔断（当日不再采集）: {domain} 原因: {reason}")
        self.tripped[domain] = reason
