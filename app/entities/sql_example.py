"""
标杆 Query-SQL 示例实体

用于 Few-shot 检索增强：在生成 SQL 前召回与当前问题语义相似的历史高准确率问答对，
显著降低复杂多表 JOIN、时间过滤与指标口径计算的幻觉率。
"""

from dataclasses import dataclass, field


@dataclass
class SQLExample:
    """标杆问答对业务实体"""

    id: str
    question: str
    sql: str
    tags: list[str] = field(default_factory=list)
