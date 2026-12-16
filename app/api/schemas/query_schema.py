"""
问数接口请求体定义

集中声明 API 层输入输出的数据结构，让路由函数只处理业务流程，
字段校验和 OpenAPI 文档生成交给 Pydantic 与 FastAPI 完成。
"""

import re
from typing import Literal

from pydantic import BaseModel, field_validator

# thread_id 会作为 checkpointer 的存储键和日志字段，只允许这个安全字符集
_THREAD_ID_PATTERN = r"[A-Za-z0-9_-]{1,64}"


class QuerySchema(BaseModel):
    """`/api/query` 请求体，承载用户输入的自然语言问题"""

    # 前端请求体中的 query 字段，例如 {"query": "统计华北地区销售额"}
    query: str

    # 多轮会话标识：同一 thread_id 的对话历史由后端 checkpointer 延续，
    # 前端每个会话生成一次 UUID，点"新会话"时重新生成
    thread_id: str = "default"

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        """限制输入长度并去除首尾空白

        超长输入会原样进入各级 LLM 提示词，直接放大 token 成本，
        且对问数场景没有任何业务价值，超限时直接 422 拒绝。
        """

        value = value.strip()
        if not value:
            raise ValueError("query 不能为空")
        if len(value) > 500:
            raise ValueError("query 长度不能超过 500 字符")
        return value

    @field_validator("thread_id")
    @classmethod
    def validate_thread_id(cls, value: str) -> str:
        """限制 thread_id 的字符集和长度

        thread_id 会作为 checkpointer 的存储键和日志字段，
        用全匹配正则限制为 ASCII 字母 数字 下划线连字符，
        注意不能用 isalnum 判断——它对中文等 Unicode 字符也返回 True。
        """

        if not re.fullmatch(_THREAD_ID_PATTERN, value or ""):
            raise ValueError("thread_id 只能包含 1 到 64 位的字母 数字 下划线和连字符")
        return value


class FeedbackSchema(BaseModel):
    """`/api/feedback` 请求体，收集用户对问数结果的点赞/点踩反馈"""

    thread_id: str = "default"
    message_id: str
    rating: Literal["up", "down"]
    query: str = ""
    sql: str | None = None
    comment: str | None = None
