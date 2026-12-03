"""
采集 manifest：断点续爬

已成功抓取的 URL 落本地 JSON 文件，重启后跳过不再重复请求
（对应设计文档"断点续爬"）。失败条目不写入成功集合，
下次运行自动重试。
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from app.core.log import logger


class Manifest:
    """已采集 URL 台账"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._entries: dict[str, dict] = {}
        if self.path.exists():
            self._entries = json.loads(self.path.read_text(encoding="utf-8"))
            logger.info(f"加载 manifest {len(self._entries)} 条: {self.path}")

    def has(self, url: str) -> bool:
        return url in self._entries

    def mark(self, url: str, status: str = "fetched", record: dict | None = None):
        """记录采集结果，同时缓存解析出的原始记录

        record 缓存让断点续爬在"不重复请求"的同时，
        重跑输出仍包含全部已采数据，而不是只含本次新抓的增量。
        record=None 表示该页没有可解析商品（如无 JSON-LD 的页面）。
        """

        self._entries[url] = {
            "status": status,
            "record": record,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }

    def get(self, url: str) -> dict | None:
        """取回缓存的原始记录，没有商品返回 None"""

        entry = self._entries.get(url)
        if not entry:
            return None
        return entry.get("record")

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._entries, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
