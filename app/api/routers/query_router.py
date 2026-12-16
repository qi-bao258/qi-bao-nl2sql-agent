"""
问数查询接口路由

负责定义前端访问的 `/api/query` 接口，把 HTTP 请求交给 QueryService，
并把问数智能体执行过程以 SSE 形式持续返回给客户端。
路由层只处理请求体、依赖声明和响应类型，不直接创建 Repository 或执行图节点。
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends
from starlette.responses import StreamingResponse

from app.api.dependencies import get_query_service
from app.api.schemas.query_schema import FeedbackSchema, QuerySchema
from app.api.security import AuthUser, get_current_user
from app.core.audit import audit_logger
from app.services.query_service import QueryService

# 当前模块只维护查询相关接口，避免后续所有 API 都挤在 main.py 中
# router 级挂载鉴权依赖：该路由下所有接口都必须携带有效 JWT（Bearer 令牌）
query_router = APIRouter(dependencies=[Depends(get_current_user)])


@query_router.post("/api/query")
async def query_handler(
    # 请求体参数：FastAPI 会把前端 JSON 自动解析成 QuerySchema
    query: QuerySchema,
    # 服务依赖：FastAPI 会调用 get_query_service，递归组装它所需的仓储和客户端
    query_service: Annotated[QueryService, Depends(get_query_service)],
    user: Annotated[AuthUser, Depends(get_current_user)],
):
    """接收用户自然语言问题，并流式返回 LangGraph 工作流输出"""

    # 问数动作进审计：谁问了什么类型的问题（只记摘要，不落完整问题原文）
    audit_logger.info(
        f"问数执行：username={user.username} role={user.role} "
        f"thread_id={query.thread_id} 问题摘要={query.query[:50]}"
    )
    return StreamingResponse(
        # query.query 是用户问题字符串；thread_id 用于延续该会话的多轮记忆
        # 将前端会话 ID 与已登录账号及角色绑定，避免同名会话复用其他账号的历史。
        query_service.query(
            query.query,
            thread_id=json.dumps([user.username, user.role, query.thread_id], ensure_ascii=False),
            role_scope=json.dumps([user.username, user.role], ensure_ascii=False),
        ),
        media_type="text/event-stream",
    )


_FEEDBACK_LOG_PATH = Path("logs/feedback.jsonl")


@query_router.post("/api/feedback")
async def feedback_handler(
    payload: FeedbackSchema,
    user: Annotated[AuthUser, Depends(get_current_user)],
):
    """记录用户对问数结果的点赞/点踩反馈，用于沉淀 Bad Case 与 Few-shot 评测飞轮"""

    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "username": user.username,
        "role": user.role,
        "thread_id": payload.thread_id,
        "message_id": payload.message_id,
        "rating": payload.rating,
        "query": payload.query[:500],
        "sql": payload.sql,
        "comment": payload.comment,
    }
    audit_logger.info(
        f"问数反馈：username={user.username} rating={payload.rating} "
        f"message_id={payload.message_id} 问题摘要={payload.query[:50]}"
    )
    _FEEDBACK_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _FEEDBACK_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"ok": True}
