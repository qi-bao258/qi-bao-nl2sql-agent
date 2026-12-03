"""
商品数据清洗器

把原始采集记录清洗成可入库的形态。纯函数实现，不依赖任何外部服务，
所有规则都可以离线单测验证。

清洗规则（对应设计文档第四节）：
- 去 HTML 标签与多余空白
- PII 脱敏：手机号 邮箱 身份证号统一替换为占位符
- 价格区间标准化为 {min, max, currency, captured_at}
- 评价摘要压缩到 200 字以内
"""

import re

# PII 正则：宁可误杀不可漏放，替换为固定占位符
_PHONE_PATTERN = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_ID_CARD_PATTERN = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")

# HTML 标签与压缩空白
_HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
_MULTI_SPACE_PATTERN = re.compile(r"\s+")

_REVIEW_SUMMARY_MAX_LEN = 200

PII_PLACEHOLDER = "[已脱敏]"


def strip_html(text: str) -> str:
    """去掉 HTML 标签并压缩多余空白，保留纯文本内容"""

    if not text:
        return ""
    text = _HTML_TAG_PATTERN.sub(" ", text)
    return _MULTI_SPACE_PATTERN.sub(" ", text).strip()


def mask_pii(text: str) -> str:
    """把文本中的手机号 邮箱 身份证号替换为占位符"""

    if not text:
        return ""
    text = _ID_CARD_PATTERN.sub(PII_PLACEHOLDER, text)
    text = _EMAIL_PATTERN.sub(PII_PLACEHOLDER, text)
    text = _PHONE_PATTERN.sub(PII_PLACEHOLDER, text)
    return text


def normalize_price_range(raw: dict, captured_at: str) -> dict:
    """把原始价格信息标准化为固定结构，无法解析时返回空对象

    缺失或非法的价格不影响入库（价格是增强信息不是主键），
    但必须返回空 dict 而不是 None，保证下游 payload 结构稳定。
    """

    if not raw:
        return {}
    try:
        min_price = round(float(raw["min"]), 2)
        max_price = round(float(raw["max"]), 2)
    except (KeyError, TypeError, ValueError):
        return {}
    if min_price <= 0 or max_price < min_price:
        return {}
    return {
        "min": min_price,
        "max": max_price,
        "currency": str(raw.get("currency") or "CNY"),
        "captured_at": captured_at,
    }


def compress_review_summary(text: str, max_len: int = _REVIEW_SUMMARY_MAX_LEN) -> str:
    """评价摘要压缩到限定长度内，截断发生在句子边界优先，其次硬截断"""

    if not text:
        return ""
    text = text.strip()
    if len(text) <= max_len:
        return text
    # 优先在最后一个句号/问号/感叹号处截断，保留可读性
    truncated = text[:max_len]
    for sep in ("。", "！", "？"):
        pos = truncated.rfind(sep)
        if pos > max_len // 2:
            return truncated[: pos + 1]
    return truncated


def clean_description(text: str) -> str:
    """组合清洗：去 HTML + PII 脱敏 + 空白压缩"""

    return mask_pii(strip_html(text))
