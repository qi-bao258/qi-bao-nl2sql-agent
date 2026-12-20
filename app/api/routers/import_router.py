"""
数据导入接口路由

POST /api/import/{target} 上传业务导出文件并导入数仓（仅 admin）
GET  /api/import/logs     最近导入日志（仅 admin）
GET  /api/import/targets  已注册的导入目标清单（登录即可，用于前端入口展示）

导入属高危写操作（直接写入数仓事实表），沿用采集接口的 admin 门禁；
严格全有或全无：任何一行失败整批拒绝，错误按行号/字段定位后在 422 响应中返回。
"""

from fastapi import APIRouter, Depends, HTTPException, UploadFile

from app.api.security import AuthUser, get_current_user, require_admin
from app.core.query_cache import query_result_cache
from app.services.data_import import data_import_service, list_targets
from app.services.data_import.parser import FileParseError
from app.services.data_import.service import MAX_FILE_BYTES, MAX_ISSUES_IN_RESPONSE

import_router = APIRouter()

# 允许的文件扩展名（解析层同样有兜底校验）
ALLOWED_EXTENSIONS = (".csv", ".xlsx")


def _check_file(file_name: str | None, size: int) -> None:
    """文件级前置检查：扩展名与大小，失败抛 4xx"""

    if not file_name or not file_name.lower().endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(
            status_code=400,
            detail="仅支持 .csv 与 .xlsx 文件，请检查上传的文件类型",
        )
    if size > MAX_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件超过 {MAX_FILE_BYTES // 1024 // 1024}MB 上限，请拆分后分批导入",
        )


@import_router.get("/api/import/targets", dependencies=[Depends(get_current_user)])
async def import_targets():
    """已注册的导入目标清单（前端据此后续扩展新表入口）"""

    return {"targets": list_targets()}


@import_router.post("/api/import/{target}")
async def upload_import(
    target: str,
    file: UploadFile,
    user: AuthUser = Depends(require_admin),
):
    """上传并导入业务数据文件（严格全有或全无，仅 admin）"""

    data = await file.read(MAX_FILE_BYTES + 1)
    file_name = file.filename or ""

    try:
        _check_file(file_name, len(data))
        outcome = await data_import_service.import_file(
            target=target, file_name=file_name, data=data, operator=user.username
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
    except FileParseError as exc:
        # parser 直接抛出的文件级错误（理论上已被 outcome 收敛，这里兜底）
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not outcome.success:
        return JSONResponse_422(outcome)
    # 写入新业务数据后立即清空问数缓存，避免返回过期统计
    query_result_cache.clear()
    return {
        "success": True,
        "batch_id": outcome.batch_id,
        "target": outcome.target,
        "file_name": outcome.file_name,
        "total_rows": outcome.total_rows,
        "inserted_rows": outcome.inserted_rows,
        "ignored_headers": outcome.ignored_headers,
        "duration_ms": outcome.duration_ms,
    }


def JSONResponse_422(outcome):
    """把被拒绝的批次转为 422 结构化响应（错误带行号/字段/原值定位）"""

    raise HTTPException(
        status_code=422,
        detail={
            "message": "导入被拒绝：文件中存在问题，未写入任何数据",
            "batch_id": outcome.batch_id,
            "total_rows": outcome.total_rows,
            "error_count": outcome.error_count,
            "issues": outcome.issue_dicts(limit=MAX_ISSUES_IN_RESPONSE),
        },
    )


@import_router.get("/api/import/logs")
async def import_logs(limit: int = 20, user: AuthUser = Depends(require_admin)):
    """最近导入日志（仅 admin），供前端展示导入历史与排查"""

    return {"logs": await data_import_service.list_logs(limit=limit)}
