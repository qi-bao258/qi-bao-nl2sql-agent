"""
商品数据去重器

跨来源商品去重的确定性规则，纯函数实现可离线单测。

三层去重（M1 精确层 + M3 近似层）：
1. URL 归一化：同一路径不同跟踪参数视为同一来源页
2. 指纹生成：规范化品牌+名称的 sha256，同商品跨次构建指纹稳定
3. 记录合并：同指纹合并（M1 精确层，dedup_records）；
   simhash 指纹汉明距离<=3 合并（M3 近似层，dedup_near_duplicates）
"""

import hashlib
import json
import re
from urllib.parse import urlsplit, urlunsplit

from app.pipeline.cleaner import strip_html
from app.pipeline.simhash import (
    DEFAULT_HAMMING_THRESHOLD,
    find_near_duplicates,
)

# URL 路径末尾的反斜杠和常见跟踪参数（前缀匹配，utm 覆盖 utm_source 等全家）
_TRACKING_PARAM_PREFIXES = ("utm", "from", "kw", "ref", "spm")


def normalize_url(url: str) -> str:
    """归一化 URL：小写域名 去掉跟踪参数与末尾斜杠 只保留协议+域名+路径"""

    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()

    scheme = parts.scheme.lower() or "https"
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/")

    kept_query = [
        pair
        for pair in parts.query.split("&")
        if pair
        and not any(
            pair.split("=")[0].lower().startswith(prefix)
            for prefix in _TRACKING_PARAM_PREFIXES
        )
    ]
    query = "&".join(kept_query)
    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_name(brand: str, name: str) -> str:
    """规范化品牌+名称：去 HTML 小写 压缩空白 去掉标点与型号空白差异"""

    text = f"{brand or ''} {name or ''}"
    text = strip_html(text).lower()
    # 中英文标点统一删除，避免 iPhone15 与 iPhone 15 指纹不一致
    text = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
    return text


def compute_fingerprint(brand: str, name: str) -> str:
    """生成内容指纹：规范化品牌+名称的 sha256"""

    normalized = normalize_name(brand, name)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def compute_content_hash(record: dict) -> str:
    """生成内容变化检测哈希：清洗后稳定字段的 canonical JSON sha256

    与 fingerprint（品牌+名称的去重依据）不同，content_hash 覆盖全部
    业务内容字段，用于增量更新：重跑管道时哈希未变的记录可直接复用
    上次的对齐结果，跳过 LLM 调用。

    刻意排除时变与派生字段：
    - captured_at / price_range.captured_at：每次采集必然变化
    - updated_at / status / id / fingerprint：时间戳、状态机与派生值
    - category 使用对齐改写前的原始标签：站点改了品类措辞应触发重新对齐
    """

    price = record.get("price_range") or {}
    payload = {
        "name": record.get("name", ""),
        "category": record.get("category", ""),
        "brand": record.get("brand", ""),
        "description": record.get("description", ""),
        "review_summary": record.get("review_summary", ""),
        "attributes": record.get("attributes") or {},
        "aliases": record.get("aliases") or [],
        "price": {k: price[k] for k in ("min", "max", "currency") if k in price},
        "source_url": record.get("source_url", ""),
    }
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def merge_records(target: dict, candidate: dict) -> dict:
    """同指纹的两条记录合并，字段取更完整的一方

    target 与 candidate 都是原始记录 dict。合并结果以 target 为骨架，
    candidate 只在 target 对应字段为空时补位，保证重跑管道时
    已有信息不会被更早的旧数据覆盖。
    """

    merged = dict(target)
    for key, value in candidate.items():
        if value in (None, "", [], {}):
            continue
        if merged.get(key) in (None, "", [], {}):
            merged[key] = value
    return merged


def dedup_records(records: list[dict]) -> tuple[list[dict], int]:
    """按指纹去重，返回去重后的记录列表和被合并掉的条数

    同指纹记录按出现顺序合并（后出现的补前出现的空位），
    保证同一商品在多次采集中的信息自动收敛为一条。
    """

    fingerprint_map: dict[str, dict] = {}
    merged_count = 0
    for record in records:
        fingerprint = record.get("fingerprint", "")
        if not fingerprint:
            fingerprint_map[id(record)] = record
            continue
        if fingerprint in fingerprint_map:
            fingerprint_map[fingerprint] = merge_records(
                fingerprint_map[fingerprint], record
            )
            merged_count += 1
        else:
            fingerprint_map[fingerprint] = record
    return list(fingerprint_map.values()), merged_count


def dedup_near_duplicates(
    records: list[dict], threshold: int = DEFAULT_HAMMING_THRESHOLD
) -> tuple[list[dict], int]:
    """simhash 近似去重（M3）：标题措辞有差异但指向同一商品的记录合并

    在精确指纹去重之后执行：组内保留首条为骨架，其余记录经
    merge_records 补位空字段后丢弃。返回去重结果与合并条数。
    """

    groups = find_near_duplicates(records, threshold)
    if not groups:
        return records, 0

    # 倒序处理避免索引位移：先收集要丢弃的索引
    dropped: set[int] = set()
    merged_count = 0
    for group in groups:
        keeper = records[group.keep_index]
        for idx in group.member_indices:
            records[group.keep_index] = merge_records(keeper, records[idx])
            keeper = records[group.keep_index]
            dropped.add(idx)
            merged_count += 1

    return [r for i, r in enumerate(records) if i not in dropped], merged_count
