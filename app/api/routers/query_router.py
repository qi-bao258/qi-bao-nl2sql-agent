"""
问数查询接口路由

负责定义前端访问的 `/api/query` 接口，把 HTTP 请求交给 QueryService，
并把问数智能体执行过程以 SSE 形式持续返回给客户端。
路由层只处理请求体、依赖声明和响应类型，不直接创建 Repository 或执行图节点。
"""

import asyncio
import json
import re
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.responses import StreamingResponse

from app.agent.llm import personal_models
from app.api.dependencies import get_query_service
from app.api.schemas.query_schema import FeedbackSchema, QuerySchema
from app.api.security import AuthUser, get_current_user, require_admin
from app.clients.lite_embeddings import LiteEmbeddings, provider_url, selected
from app.conf.app_config import app_config
from app.core.audit import audit_logger
from app.core.lite_runtime import LITE, query_budget, usage_report
from app.core.workspace_models import (
    WorkspaceModels,
    directory,
    endpoints,
    load_models,
    save_encrypted,
    save_models,
)
from app.services.query_service import QueryService

# 当前模块只维护查询相关接口，避免后续所有 API 都挤在 main.py 中
# router 级挂载鉴权依赖：该路由下所有接口都必须携带有效 JWT（Bearer 令牌）
query_router = APIRouter(dependencies=[Depends(get_current_user)])


@query_router.get("/api/models/options")
async def model_options():
    cfg = load_models()
    return {
        "urls": [cfg.url, *[u for u in endpoints() if u != cfg.url]],
        "model": cfg.model,
        "fast": cfg.fast,
        "configured": bool(cfg.key),
        "independentFast": bool(cfg.fast_key),
        "saved": bool(cfg.revision),
    }


def workspace_settings(request: Request):
    current = load_models()
    h = request.headers
    url = h.get("x-model-url", "")
    model = h.get("x-model-name", "")
    fast = h.get("x-model-fast", "")
    key = h.get("x-model-key", "")
    quick = h.get("x-model-fast-key", "")
    if url == current.url:
        key = key or current.key
        if h.get("x-model-reuse") != "true":
            quick = quick or current.fast_key
    if quick and not fast:
        raise HTTPException(400, "使用独立密钥请填写轻量模型名称")
    validate_settings(url, model, fast, key, quick)
    return WorkspaceModels(url, model, fast, key, quick)


@query_router.put("/api/models/workspace")
async def update_workspace(request: Request, admin: AuthUser = Depends(require_admin)):
    save_models(workspace_settings(request))
    audit_logger.info(f"管理员 {admin.username} 更新工作台模型配置")
    return await model_options()


@query_router.delete("/api/models/workspace")
async def reset_workspace(admin: AuthUser = Depends(require_admin)):
    (directory() / "defaults.enc").unlink(missing_ok=True)
    audit_logger.info(f"管理员 {admin.username} 恢复工作台模型配置")
    return await model_options()


def validate_settings(url, name, fast, key, quick=""):
    if url not in endpoints() or not all(
        re.fullmatch(r"[!-~]{1,512}", k) for k in (key, quick or key)
    ):
        raise HTTPException(400, "请选择允许的服务地址并填写有效 API Key")
    for model in [name, fast or name]:
        if not re.fullmatch(r"[a-zA-Z0-9_./:@+-]{1,160}", model):
            raise HTTPException(400, "模型名称格式不正确")


def model_settings(request: Request):
    headers = request.headers
    key = headers.get("x-model-key", "")
    url = headers.get("x-model-url", "")
    name = headers.get("x-model-name", "")
    fast = headers.get("x-model-fast", "")
    if not any((name, key, url, fast)):
        return None
    validate_settings(url, name, fast, key)
    return url, name, fast, key


@query_router.post("/api/models/test")
async def test_models(request: Request):
    if LITE:
        raise HTTPException(403, "轻量版请通过管理员配置工作台模型")
    settings = model_settings(request)
    if not settings:
        raise HTTPException(400, "请填写个人配置")
    return await check_connection(settings)


@query_router.post("/api/models/workspace/test", dependencies=[Depends(require_admin)])
async def test_workspace(request: Request):
    return await check_connection(workspace_settings(request)[:5])


async def check_connection(settings):
    try:
        async with asyncio.timeout(30), personal_models(*settings) as (main, fast):
            await main.ainvoke("Reply OK")
            if main is not fast:
                await fast.ainvoke("Reply OK")
    except Exception:
        raise HTTPException(
            502, "连接失败，请检查服务地址、模型名称、密钥及额度"
        ) from None
    return {"ok": True}


@query_router.get("/api/lite/status", dependencies=[Depends(require_admin)])
async def lite_status():
    if not LITE:
        return {"lite": False}
    from app.clients.embedding_client_manager import embedding_client_manager

    client = embedding_client_manager.client
    name, key = selected()
    return {
        "lite": True,
        "url": provider_url(),
        "model": name,
        "configured": bool(key),
        "activeModel": client.model if client.key else "本地词法向量",
        "dimension": client.size,
        "pending": key != client.key or name != client.model,
        "usage": usage_report(),
    }


@query_router.put("/api/lite/embedding")
async def save_embedding(request: Request, admin: AuthUser = Depends(require_admin)):
    if not LITE:
        raise HTTPException(404)
    name = request.headers.get("x-embedding-model", "")
    key = request.headers.get("x-embedding-key", "") or selected()[1]
    if not re.fullmatch(r"[a-zA-Z0-9_./:@+-]{1,160}", name) or not re.fullmatch(
        r"[!-~]{1,512}", key
    ):
        raise HTTPException(400, "请填写模型 ID 和密钥")
    try:
        await LiteEmbeddings(name, key, app_config.qdrant.embedding_size).aembed_query(
            "订单金额"
        )
    except Exception:
        raise HTTPException(
            502, "向量测试失败，请核对服务地址、模型、维度和密钥"
        ) from None
    save_encrypted("embedding.enc", dict(model=name, key=key, url=provider_url()))
    audit_logger.info(f"管理员 {admin.username} 更新向量服务，等待重建索引")
    return await lite_status()


@query_router.post("/api/query")
async def query_handler(
    # 请求体参数：FastAPI 会把前端 JSON 自动解析成 QuerySchema
    query: QuerySchema,
    request: Request,
    usage: Annotated[object, Depends(query_budget)],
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
    settings = None if LITE else model_settings(request)
    workspace = None if settings else load_models()
    if workspace and not workspace.key:
        raise HTTPException(400, "请联系管理员在侧栏「模型配置」中填写 API Key")
    scope = [user.username, user.role, user.history_id or user.account_id]
    cache_scope = [*scope, *settings[:3]] if settings else [*scope, workspace.revision]
    if workspace and workspace.revision:
        settings = workspace[:5]

    async def stream():
        async with personal_models(*settings) if settings else nullcontext():
            async for event in query_service.query(
                query.query,
                thread_id=json.dumps([*scope, query.thread_id], ensure_ascii=False),
                role_scope=json.dumps(cache_scope, ensure_ascii=False),
                usage=usage,
            ):
                yield event

    return StreamingResponse(stream(), media_type="text/event-stream")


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
    if (
        LITE
        and _FEEDBACK_LOG_PATH.exists()
        and _FEEDBACK_LOG_PATH.stat().st_size > 5 * 1024 * 1024
    ):
        _FEEDBACK_LOG_PATH.replace(_FEEDBACK_LOG_PATH.with_suffix(".previous"))
    with _FEEDBACK_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"ok": True}
