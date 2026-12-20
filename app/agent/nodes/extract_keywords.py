"""
关键词抽取节点

负责从用户自然语言问题中识别检索线索
后续字段召回 字段取值召回和指标召回都会基于这些关键词展开
"""

import os

if os.getenv("SHOPKEEPER_MODE") != "lite":
    import jieba.analyse
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger

# 关键词数量上限：下游每个关键词要做 1 次 embedding + 1 次向量检索，
# 长问题不截断会线性放大召回阶段的延迟和 embedding 成本
MAX_KEYWORDS = 8


async def extract_keywords(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """抽取用户问题中的关键词，并通过流式输出反馈当前进度"""

    step = "抽取关键词"
    writer = runtime.stream_writer
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        query = state["query"]

        # 只保留更可能承载业务含义的词性，减少“的、帮我、一下”这类无检索价值的噪声
        allow_pos = (
            "n",  # 名词: 商品、订单、销售额
            "nr",  # 人名: 张三、李四
            "ns",  # 地名: 华北、北京、上海
            "nt",  # 机构团体名: 门店、品牌、渠道
            "nz",  # 其他专有名词: SKU、GMV、AOV
            "v",  # 动词: 统计、对比、查询
            "vn",  # 名动词: 销售、成交、退款
            "a",  # 形容词: 新增、有效、活跃
            "an",  # 名形词: 可用、有效、异常
            "eng",  # 英文: GMV、SKU、ROI
            "i",  # 成语或习用语，避免遗漏整体表达
            "l",  # 常用固定短语，例如“销售总额”
        )

        # extract_tags 会基于 TF-IDF 抽取关键词，并按 allowPOS 做词性过滤，
        # 返回结果本身按 TF-IDF 权重从高到低排序
        if os.getenv("SHOPKEEPER_MODE") == "lite":
            from app.conf.meta_config import load_meta_config
            from app.repositories.lite_values import tokens

            meta = load_meta_config()
            fields = [c for t in meta.tables or [] for c in t.columns]
            terms = {
                a
                for item in [*fields, *(meta.metrics or [])]
                for a in [item.name, *(item.alias or [])]
                if a and a.casefold() in query.casefold()
            }
            tfidf_keywords = sorted(terms, key=lambda a: (-len(a), a)) + [
                s for s in tokens(query) if len(s) > 1
            ]
        else:
            tfidf_keywords = jieba.analyse.extract_tags(query, allowPOS=allow_pos)

        # 保留原始问题作为兜底检索入口，避免关键词切分不准时丢掉完整语义；
        # 保序去重（完整问题权重最高放最前），并截断到上限，
        # 防止下游召回阶段对每个关键词各做一次 embedding + 向量检索导致成本放大
        keywords: list[str] = [query]
        seen = {query}
        for keyword in tfidf_keywords:
            if keyword in seen:
                continue
            if len(keywords) >= MAX_KEYWORDS:
                break
            keywords.append(keyword)
            seen.add(keyword)

        writer({"type": "progress", "step": step, "status": "success"})
        logger.info(f"抽取关键词成功: {keywords}")
        return {"keywords": keywords}
    except Exception as e:
        logger.error(f"抽取关键词失败: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
