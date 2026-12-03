"""
认证路由

POST /api/auth/login  用户名密码换 JWT
POST /api/auth/refresh 用有效旧令牌换新令牌（滚动续期，避免 24h 后工作被打断）
GET  /api/auth/me     返回当前用户信息（前端初始化登录态用）

登录失败的统一时序：无论「用户不存在」还是「密码错误」都返回同一句 401 文案，
避免攻击者通过响应差异枚举有效用户名；具体原因只进审计日志。
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_meta_session
from app.api.security import (
    AuthUser,
    create_access_token,
    get_current_user,
    verify_password,
)
from app.core.audit import audit_logger
from app.models.app_user import AppUserMySQL

auth_router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    role: str


# 统一 401 文案：不区分「用户不存在」与「密码错误」
_UNIFIED_LOGIN_ERROR = HTTPException(status_code=401, detail="用户名或密码错误")


@auth_router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    session: AsyncSession = Depends(get_meta_session),
) -> TokenResponse:
    """用户名密码登录，签发访问令牌"""

    result = await session.scalars(
        select(AppUserMySQL).where(AppUserMySQL.username == body.username)
    )
    user = result.first()

    if user is None or not verify_password(body.password, user.password_hash):
        audit_logger.warning(f"登录失败：username={body.username}（凭证不匹配）")
        raise _UNIFIED_LOGIN_ERROR
    if not user.is_active:
        audit_logger.warning(f"登录拒绝：username={body.username}（账户已禁用）")
        raise _UNIFIED_LOGIN_ERROR

    token = create_access_token(user.username, user.role)
    audit_logger.info(f"登录成功：username={user.username} role={user.role}")
    return TokenResponse(
        access_token=token, username=user.username, role=user.role
    )


@auth_router.post("/refresh", response_model=TokenResponse)
async def refresh_token(user: AuthUser = Depends(get_current_user)) -> TokenResponse:
    """用有效旧令牌签发新令牌（滚动续期）"""

    return TokenResponse(
        access_token=create_access_token(user.username, user.role),
        username=user.username,
        role=user.role,
    )


@auth_router.get("/me")
async def me(user: AuthUser = Depends(get_current_user)) -> dict:
    """返回当前登录用户信息，前端用于恢复登录态"""

    return {"username": user.username, "role": user.role}
