"""集中处理字段、指标、取值三路检索的关键词扩展。"""

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate

from app.agent.metrics import matching_metrics
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt


async def retrieval_terms(
    query: str, keywords: list[str], kind: str, model
) -> list[str]:
    """完整原问题与明确指标同时存在时跳过扩展。扩展异常仍检索已有关键词。"""
    terms = list(dict.fromkeys(keywords))
    if query in terms and matching_metrics(query):
        return terms
    try:
        prompt = PromptTemplate(
            template=load_prompt(f"extend_keywords_for_{kind}_recall"),
            input_variables=["query"],
        )
        expanded = await (prompt | model | JsonOutputParser()).ainvoke({"query": query})
        if isinstance(expanded, list):
            extra = [s.strip() for s in expanded if isinstance(s, str) and s.strip()]
            return list(dict.fromkeys([*terms, *extra[:6]]))
    except Exception as exc:
        logger.warning(f"{kind} 扩展失败，改用原始关键词：{type(exc).__name__}")
    return terms
