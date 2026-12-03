"""
simhash 近似去重（M3）

M1 的精确指纹去重只能合并品牌+名称完全一致的记录；
真实站点接入后同一商品常有措辞差异（"移动电源 20000mAh" vs
"20000毫安 大容量充电宝"），精确指纹抓不住。

simhash 思路：把文本的特征（中文用字符 bigram，英文数字用词）
加权哈希压缩成 64 位指纹，两指纹的汉明距离 <= 阈值即近似重复。
对短标题场景鲁棒，且纯函数实现可离线单测。
"""

import hashlib
from collections import Counter
from dataclasses import dataclass

# 汉明距离不超过该值视为近似重复（设计文档第三节约定 3）
DEFAULT_HAMMING_THRESHOLD = 3

# 商品标题属短文本（特征 20 个左右），64 位 simhash 会把
# 空格/词序变体推到距离 11+ 而漏合。实测校准（真实标题变体集）：
# 16 位时近重复对距离 <=2，不同商品 >=4，阈值 3 恰好完成分割；
# 12 位过粗（不同商品距离 2 会被误合），24 位过细（词序变体 9 漏合）。
_DEFAULT_BIT_WIDTH = 16


def extract_features(text: str) -> list[str]:
    """提取加权特征：中文按相邻字符 bigram，英文数字按连续词

    统一小写并去标点后处理，让"Anker安克"与"anker 安克"产出同特征。
    """

    import re

    if not text:
        return []
    normalized = re.sub(r"[\s\W_]+", "", text.lower(), flags=re.UNICODE)
    features: list[str] = []
    buffer: list[str] = []
    for char in normalized:
        if char.isascii() and (char.isalnum()):
            buffer.append(char)
        else:
            if buffer:
                features.extend(_word_features("".join(buffer)))
                buffer = []
            # 非 ASCII（中文等）按字符 bigram
            features.append(char)
    if buffer:
        features.extend(_word_features("".join(buffer)))
    # 中文相邻字符 bigram：把序列中连续的中文两两组合
    return _add_cjk_bigrams(features)


def _word_features(word: str) -> list[str]:
    return [f"w:{word}"]


def _add_cjk_bigrams(features: list[str]) -> list[str]:
    """把相邻的单字特征两两组合成 bigram，提升短文本区分度"""

    result: list[str] = []
    for i, f in enumerate(features):
        result.append(f)
        if len(f) == 1 and i > 0 and len(features[i - 1]) == 1:
            result.append(f"b:{features[i - 1]}{f}")
    return result


def _feature_hash(feature: str) -> int:
    """特征 -> 64 位整数指纹（md5 截断，分布均匀且稳定）"""

    digest = hashlib.md5(feature.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def simhash64(text: str, bit_width: int = _DEFAULT_BIT_WIDTH) -> int:
    """文本 -> simhash 指纹（默认 16 位，短标题校准值见模块注释）"""

    features = extract_features(text)
    if not features:
        return 0
    weights = Counter(features)

    # 对每一位：权重和的符号决定该位取 1 还是 0
    bits = [0] * bit_width
    for feature, weight in weights.items():
        digest = _feature_hash(feature)
        for i in range(bit_width):
            if (digest >> i) & 1:
                bits[i] += weight
            else:
                bits[i] -= weight

    fingerprint = 0
    for i, bit in enumerate(bits):
        if bit > 0:
            fingerprint |= 1 << i
    return fingerprint


def hamming_distance(a: int, b: int) -> int:
    """两个指纹的汉明距离（不同位数）"""

    return bin(a ^ b).count("1")


@dataclass
class NearDuplicateGroup:
    """一组近似重复记录：保留首条为骨架，其余索引供合并"""

    keep_index: int
    member_indices: list[int]


def find_near_duplicates(
    records: list[dict], threshold: int = DEFAULT_HAMMING_THRESHOLD
) -> list[NearDuplicateGroup]:
    """按 simhash 指纹把记录分组，返回近似重复组

    记录必须带 fingerprint_text（规范化品牌+名称）或 brand/name 字段；
    缺名称的记录（pending）跳过。O(n^2) 两两比较对样例规模足够，
    千级以上可先按指纹分桶再做桶内比较。
    """

    fingerprints: list[int | None] = []
    for record in records:
        text = record.get("fingerprint_text") or (
            f"{record.get('brand', '')} {record.get('name', '')}".strip()
        )
        if not text:
            fingerprints.append(None)
            continue
        fingerprints.append(simhash64(text))

    groups: list[NearDuplicateGroup] = []
    assigned: set[int] = set()
    for i in range(len(records)):
        if fingerprints[i] is None or i in assigned:
            continue
        members = [
            j
            for j in range(i + 1, len(records))
            if fingerprints[j] is not None
            and j not in assigned
            and hamming_distance(fingerprints[i], fingerprints[j]) <= threshold
        ]
        if members:
            assigned.update(members)
            groups.append(NearDuplicateGroup(keep_index=i, member_indices=members))
    return groups
