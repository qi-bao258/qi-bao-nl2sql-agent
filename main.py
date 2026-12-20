"""
FastAPI 应用入口

负责创建后端应用实例，注册应用生命周期函数，并把各业务模块中的 router
挂载到同一个 app 上。HTTP 请求会先进入这里创建的 app，再按路由分发到
具体的接口处理函数。
"""

import asyncio
import os
import sys
import uuid

# Windows 默认 ProactorEventLoop 与 psycopg 异步模式不兼容（checkpoint 持久化依赖），
# 必须在创建任何连接前切到 SelectorEventLoop；非 Windows 平台不受影响
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def selector_loop_factory(use_subprocess: bool = False) -> asyncio.SelectorEventLoop:
    """uvicorn --loop 自定义工厂：强制 SelectorEventLoop

    uvicorn 在 Windows 上硬编码使用 ProactorEventLoop，且先建 loop 再导入应用，
    模块内设置 policy 为时已晚；通过 --loop main:selector_loop_factory 注入本工厂。
    """

    return asyncio.SelectorEventLoop()

from fastapi import FastAPI, Request  # noqa: E402  # 必须在 loop 策略设置之后导入
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from app.api.lifespan import lifespan  # noqa: E402
from app.api.routers.auth_router import auth_router  # noqa: E402
from app.api.routers.import_router import import_router  # noqa: E402
from app.api.routers.product_router import product_router  # noqa: E402
from app.api.routers.query_router import query_router  # noqa: E402
from app.core.context import request_id_ctx_var  # noqa: E402

# lifespan 交给 FastAPI 管理，用于在服务启动和关闭时统一初始化与释放外部客户端
from app.core.lite_runtime import LITE, allowed  # noqa: E402

app = FastAPI(lifespan=lifespan, openapi_url=None if LITE else "/openapi.json")

# CORS：开发与同域部署无需此项（前端走同源/代理）；当前端部署在独立域名
# （如 Cloudflare Pages/Workers）而后端在另一域名时必须配置。
# 通过 CORS_ORIGINS 环境变量声明允许的前端来源，逗号分隔；"*" 表示放开（仅限演示）。
_cors_origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# 把查询路由注册进应用；没有挂载时，/docs 和真实 HTTP 请求都访问不到该接口
app.include_router(query_router)

# 登录与令牌路由（无需携带令牌即可访问 login，其余接口由各 router 自行挂门禁）
app.include_router(auth_router)

# 商品数据只读路由：前端「查看当前数据」弹窗使用
app.include_router(product_router)

# 数据导入路由：业务导出文件 -> 电商数仓（仅 admin，严格全有或全无）
app.include_router(import_router)


@app.get("/healthz")
async def healthz():
    """无鉴权健康探针：容器 healthcheck 与负载均衡探活使用，不暴露任何业务信息"""
    return {"status": "ok"}


@app.middleware("http")
async def add_request_id(request: Request, call_next):
    # 请求被处理之前
    if LITE and request.url.path.startswith("/api/") and not allowed(request):
        return JSONResponse({"detail":"请求过于频繁，请稍后再试"},status_code=429)
    request_id = uuid.uuid4()
    request_id_ctx_var.set(request_id)
    response = await call_next(request)
    # 请求被处理之后
    return response


if LITE:
    from app.scripts.lite_check import readiness

    @app.get("/internal/ready")
    async def lite_ready(request: Request):
        if not request.client or request.client.host!="127.0.0.1":
            return JSONResponse({"status":"forbidden"},status_code=403)
        return await readiness()
