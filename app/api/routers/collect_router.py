"""
知识库更新接口路由

POST /api/collect       触发一次 采集->入库 后台作业（202；运行中重复触发返回 409）
GET  /api/collect/status 轮询作业状态（idle/running/success/failed + 两阶段报告）

触发采集属于高危写操作（影响知识库内容），要求 admin 角色；状态轮询仅要求登录。
"""

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.api.security import require_admin
from app.services.collect_service import collect_service

collect_router = APIRouter()


@collect_router.post("/api/collect", dependencies=[Depends(require_admin)])
async def trigger_collect():
    """触发知识库更新作业；仅 admin 角色，作业在后台执行"""

    started, state = await collect_service.trigger()
    if not started:
        # 409 Conflict：已有作业在运行，携带当前状态供前端展示
        return JSONResponse(status_code=409, content=state)
    return JSONResponse(status_code=202, content=state)


@collect_router.get("/api/collect/status", dependencies=[Depends(require_admin)])
async def collect_status():
    """返回当前作业状态快照，前端运行期间每 2 秒轮询一次（仅 admin）"""

    return collect_service.state
