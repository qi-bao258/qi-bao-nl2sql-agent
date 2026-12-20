"""
标杆 Query-SQL Few-shot 召回节点

在生成 SQL 前检索与用户问题最相似的标杆问答对，作为上下文示例注入生成提示词。
优先走 Qdrant 向量语义检索；若向量集合尚未初始化或检索异常，自动降级为基于
jieba 分词的本地标杆用例词法相似度召回，保证零配置环境下也能开箱即用。
"""

import json
import os
from functools import lru_cache
from pathlib import Path

if os.getenv("SHOPKEEPER_MODE") == "lite":
    from app.repositories.lite_values import tokens as tokenize
else:
    from jieba import lcut as tokenize
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger

_DEFAULT_EXAMPLES_PATH = (
    Path(__file__).resolve().parent.parent.parent.parent / "conf" / "sql_examples.jsonl"
)
_TOP_K_EXAMPLES = 3


@lru_cache(maxsize=1)
def _load_local_sql_examples(path_str: str | None = None) -> list[dict]:
    """加载并缓存本地标杆 Query-SQL 用例，用于无向量集合时的降级召回"""

    path = Path(path_str) if path_str else _DEFAULT_EXAMPLES_PATH
    if not path.exists():
        return []
    examples: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                if item.get("question") and item.get("expected_sql"):
                    examples.append(
                        {
                            "question": item["question"],
                            "sql": item["expected_sql"],
                            "tokens": set(tokenize(item["question"])),
                        }
                    )
            except json.JSONDecodeError:
                continue
    return examples


def search_local_sql_examples(
    query: str,
    keywords: list[str] | None = None,
    limit: int = _TOP_K_EXAMPLES,
    examples_path: str | None = None,
) -> list[dict]:
    """基于分词 Jaccard 相似度从本地标杆用例中召回最相关的 Few-shot 示例"""

    examples = _load_local_sql_examples(examples_path)
    if not examples or not query:
        return []

    normalized_query = query.strip()
    query_tokens = set(tokenize(normalized_query))
    if keywords:
        query_tokens.update(keywords)
    if not query_tokens:
        return []

    scored: list[tuple[float, dict]] = []
    for ex in examples:
        # 跳过完全相同的问题，避免评测集自命中导致数据泄漏
        if ex["question"].strip() == normalized_query:
            continue
        ex_tokens: set[str] = ex["tokens"]
        union = query_tokens | ex_tokens
        if not union:
            continue
        score = len(query_tokens & ex_tokens) / len(union)
        if score > 0.15:
            scored.append((score, {"question": ex["question"], "sql": ex["sql"]}))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]


async def recall_sql_example(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """召回与当前问题最相近的标杆 Query-SQL 示例"""

    writer = runtime.stream_writer
    step = "召回标杆SQL示例"
    writer({"type": "progress", "step": step, "status": "running"})

    query = state["query"]
    keywords = state.get("keywords") or []

    try:
        examples: list[dict] = []
        sql_example_repo = runtime.context.get("sql_example_qdrant_repository")
        embedding_client = runtime.context.get("embedding_client")

        if sql_example_repo is not None and embedding_client is not None:
            try:
                embedding = await embedding_client.aembed_query(query)
                hits = await sql_example_repo.search(embedding, limit=_TOP_K_EXAMPLES)
                examples = [
                    {"question": hit.question, "sql": hit.sql}
                    for hit in hits
                    if hit.question.strip() != query.strip()
                ][:_TOP_K_EXAMPLES]
            except Exception as e:
                logger.warning(f"Qdrant 标杆 SQL 召回失败，降级使用本地词法召回: {e}")

        if not examples:
            examples = search_local_sql_examples(query, keywords=keywords)

        logger.info(f"召回标杆 SQL 示例 {len(examples)} 条")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"retrieved_sql_examples": examples}
    except Exception as e:
        logger.warning(f"{step} 降级为空示例: {e}")
        writer({"type": "progress", "step": step, "status": "degraded"})
        return {"retrieved_sql_examples": []}
