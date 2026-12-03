"""
页面抓取器

两种实现共用同一接口，采集编排层不感知差异：
- HttpFetcher：真实网络抓取，带诚实 UA、无登录态、无 Cookie
- FileFetcher：本地 fixtures 抓取（样例数据管道），离线可重复

合规约定（设计文档 3.1/3.2）：不携带任何登录态，只采公开可见内容。
"""

from dataclasses import dataclass
from pathlib import Path

import httpx

from app.core.log import logger


@dataclass
class FetchResult:
    """一次页面抓取的最小结果"""

    url: str
    status_code: int
    text: str = ""


class FetchError(Exception):
    """抓取失败（网络错误或重试耗尽）"""


class HttpFetcher:
    """真实 HTTP 抓取：诚实 UA + 零登录态

    Accept/Accept-Language 是内容协商头（声明接受中文网页），
    不涉及身份伪装；UA 始终使用配置里的诚实爬虫标识。
    """

    def __init__(self, user_agent: str, timeout: float = 30.0):
        # 显式不带 Cookie 与默认浏览器头；follow_redirects 保持诚实身份
        self.client = httpx.AsyncClient(
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
            timeout=timeout,
            follow_redirects=True,
        )

    async def fetch(self, url: str) -> FetchResult:
        response = await self.client.get(url)
        return FetchResult(
            url=url, status_code=response.status_code, text=response.text
        )

    async def fetch_robots(self, domain: str) -> str:
        """拉取站点 robots.txt 快照文本

        404 = 站点没有 robots.txt，按协议语义返回空文本（全站允许）；
        其他异常响应（如被反爬 302 弹回的页面）原样返回，
        由采集器做指令行校验后决定是否 fail-closed。
        """

        response = await self.client.get(f"https://{domain}/robots.txt")
        if response.status_code == 404:
            logger.info(f"站点无 robots.txt（全站允许）: {domain}")
            return ""
        return response.text

    async def close(self):
        await self.client.aclose()


class FileFetcher:
    """本地 fixtures 抓取：URL 映射为 fixtures_dir/<域名>/<路径>.html

    与 HttpFetcher 行为对齐：robots.txt 路径返回文本，
    不存在的页面返回 404，status_overrides 允许测试注入 429 等状态码。
    """

    def __init__(self, fixtures_dir: str | Path, status_overrides: dict | None = None):
        self.fixtures_dir = Path(fixtures_dir)
        self.status_overrides = status_overrides or {}

    def _fixture_path(self, url: str) -> Path:
        from app.collector.compliance import extract_domain

        domain = extract_domain(url)
        path = urlsplit_path(url)
        return self.fixtures_dir / domain / f"{path}.html"

    async def fetch(self, url: str) -> FetchResult:
        if url in self.status_overrides:
            # 测试用注入：模拟 429/503 等异常响应，不落地成文件
            return FetchResult(url=url, status_code=self.status_overrides[url])
        path = self._fixture_path(url)
        if not path.exists():
            return FetchResult(url=url, status_code=404)
        return FetchResult(
            url=url, status_code=200, text=path.read_text(encoding="utf-8")
        )

    async def fetch_robots(self, domain: str) -> str:
        path = self.fixtures_dir / domain / "robots.txt"
        if not path.exists():
            # 无 robots 文件按空处理（RobotFileParser 空文本=全站允许），
            # 但快照仍会留痕，保证 check 的 fail-closed 语义可被审计
            logger.warning(f"站点缺少 robots.txt 快照: {domain}")
            return ""
        return path.read_text(encoding="utf-8")


def urlsplit_path(url: str) -> str:
    """提取 URL 路径并去掉首尾斜杠，作为 fixtures 文件名"""

    from urllib.parse import urlsplit

    return urlsplit(url).path.strip("/")
