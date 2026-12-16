"""仅对独立首问缓存结果。金额、比较符、词序和商品编码必须完整保留。"""

import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from difflib import SequenceMatcher

from app.conf.app_config import app_config

# 包含明显指代/追问词的短句不走跨会话全局缓存，避免在多轮上下文中错配
_CONTEXTUAL_PRONOUN_RE = re.compile(r"^(那|还有|再|它|这个|那个|其中|上面|刚才)")


def _normalize_query(query: str) -> str:
    return query.strip().rstrip("？?。").rstrip()


def _variant(query: str) -> str:
    # 只接受受限的时间短语变体，禁止用无序词集相似度复用经营数据。
    return re.sub(r"(?<=季度)的(?=总(?:销售额|销量|订单量|退款金额))", "", query)


@dataclass
class TurnCache:
    scope: str
    key: str | None = None


@dataclass
class _CacheEntry:
    role_scope: str
    normalized_query: str
    events: list[dict]
    created_at: float


class QueryResultCache:
    """进程内高频问数 LRU + TTL 缓存"""

    def __init__(
        self,
        enabled: bool | None = None,
        ttl_seconds: int | None = None,
        max_size: int | None = None,
        similarity_threshold: float | None = None,
    ):
        cfg = app_config.query_cache
        self.enabled = cfg.enabled if enabled is None else enabled
        self.ttl_seconds = cfg.ttl_seconds if ttl_seconds is None else ttl_seconds
        self.max_size = cfg.max_size if max_size is None else max_size
        self.similarity_threshold = (
            cfg.similarity_threshold
            if similarity_threshold is None
            else similarity_threshold
        )
        self._entries: OrderedDict[tuple[str, str], _CacheEntry] = OrderedDict()

    def _is_cacheable_query(self, query: str) -> bool:
        text = query.strip()
        if not self.enabled or len(text) < 4:
            return False
        if _CONTEXTUAL_PRONOUN_RE.search(text):
            return False
        return True

    def _evict_expired(self, now: float) -> None:
        expired_keys = [
            key
            for key, entry in self._entries.items()
            if now - entry.created_at > self.ttl_seconds
        ]
        for key in expired_keys:
            self._entries.pop(key, None)

    def get(self, query: str, role_scope: str = "default") -> list[dict] | None:
        """按角色作用域检索精确或限定短语缓存事件列表"""
        if not self._is_cacheable_query(query):
            return None

        now = time.monotonic()
        self._evict_expired(now)

        norm = _normalize_query(query)
        exact_key = (role_scope, norm)
        if exact_key in self._entries:
            self._entries.move_to_end(exact_key)
            return list(self._entries[exact_key].events)

        if self.similarity_threshold < 1:
            for key, entry in reversed(self._entries.items()):
                if entry.role_scope != role_scope or _variant(norm) != _variant(
                    entry.normalized_query
                ):
                    continue
                if (
                    SequenceMatcher(None, norm, entry.normalized_query).ratio()
                    >= self.similarity_threshold
                ):
                    self._entries.move_to_end(key)
                    return list(entry.events)
        return None

    def set(self, query: str, events: list[dict], role_scope: str = "default") -> None:
        """仅缓存成功产出数据结果且无错误事件的问数序列"""
        if not self._is_cacheable_query(query) or not events:
            return
        has_result = any(e.get("type") == "result" for e in events)
        has_error = any(e.get("type") == "error" or e.get("status") == "degraded" for e in events)
        if not has_result or has_error:
            return

        now = time.monotonic()
        self._evict_expired(now)

        norm = _normalize_query(query)
        key = (role_scope, norm)
        self._entries[key] = _CacheEntry(
            role_scope=role_scope,
            normalized_query=norm,
            events=list(events),
            created_at=now,
        )
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_size:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        """数据导入或元数据变更后清空缓存，保证结果一致性"""
        self._entries.clear()


# 全局单例缓存，供 QueryService 读写与 import_router 失效
query_result_cache = QueryResultCache()
