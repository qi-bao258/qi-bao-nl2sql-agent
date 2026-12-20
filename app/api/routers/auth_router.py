"""
认证路由

POST /api/auth/login  用户名密码换 JWT
POST /api/auth/refresh 用有效旧令牌换新令牌（滚动续期，避免 24h 后工作被打断）
GET  /api/auth/me     返回当前用户信息（前端初始化登录态用）

登录失败的统一时序：无论「用户不存在」还是「密码错误」都返回同一句 401 文案，
避免攻击者通过响应差异枚举有效用户名；具体原因只进审计日志。
"""

import asyncio
import os
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_meta_session
from app.api.security import (
    AuthUser,
    account_id,
    create_access_token,
    get_current_user,
    hash_password,
    require_admin,
    verify_password,
)
from app.conf.app_config import app_config
from app.core.audit import audit_logger
from app.core.lite_runtime import LITE, throttle
from app.models.app_user import AppUserMySQL

auth_router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    account_id: str
    history_id: str | None = None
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

    if LITE and user and not throttle(("credentials", user.username), 8, 300):
        raise HTTPException(429, "该账号登录尝试过于频繁，请稍后再试")
    if user is None or not await asyncio.to_thread(
        verify_password, body.password, user.password_hash
    ):
        audit_logger.warning(f"登录失败：username={body.username}（凭证不匹配）")
        raise _UNIFIED_LOGIN_ERROR
    if not user.is_active:
        audit_logger.warning(f"登录拒绝：username={body.username}（账户已禁用）")
        raise _UNIFIED_LOGIN_ERROR

    token = create_access_token(user.username, user.role, account_id(user))
    audit_logger.info(f"登录成功：username={user.username} role={user.role}")
    return TokenResponse(
        access_token=token,
        account_id=account_id(user),
        history_id=user.history_id,
        username=user.username,
        role=user.role,
    )


@auth_router.post("/refresh", response_model=TokenResponse)
async def refresh_token(user: AuthUser = Depends(get_current_user)) -> TokenResponse:
    """用有效旧令牌签发新令牌（滚动续期）"""

    return TokenResponse(
        access_token=create_access_token(user.username, user.role, user.account_id),
        account_id=user.account_id,
        history_id=user.history_id,
        username=user.username,
        role=user.role,
    )


@auth_router.get("/me")
async def me(user: AuthUser = Depends(get_current_user)) -> dict:
    """返回当前登录用户信息，前端用于恢复登录态"""

    return {"username": user.username, "role": user.role}


def registration_enabled() -> bool:
    return (
        os.getenv(
            "ALLOW_REGISTRATION", "false" if app_config.api.env == "prod" else "true"
        ).lower()
        == "true"
    )


@auth_router.get("/options")
async def auth_options():
    return {"registration": registration_enabled(), "lite": LITE}


@auth_router.post("/register", status_code=201)
async def register(
    body: LoginRequest, session: AsyncSession = Depends(get_meta_session)
) -> TokenResponse:
    if not registration_enabled():
        raise HTTPException(403, "当前工作台未开放注册")
    row = await _create_account(session, body, "analyst")
    return await refresh_token(AuthUser(row.username, row.role, account_id(row)))


class CreateUser(LoginRequest):
    role: Literal["admin", "analyst"] = "analyst"


@auth_router.post("/users", status_code=201)
async def create_user(
    body: CreateUser,
    admin: AuthUser = Depends(require_admin),
    session: AsyncSession = Depends(get_meta_session),
):
    row = await _create_account(session, body, body.role)
    audit_logger.info(
        f"管理员 {admin.username} 创建账号 {row.username} role={row.role}"
    )
    return member_info(row)


def member_info(row: AppUserMySQL):
    return {
        "username": row.username,
        "role": row.role,
        "active": row.is_active,
        "account_id": account_id(row),
    }


@auth_router.get("/users", dependencies=[Depends(require_admin)])
async def list_users(session: AsyncSession = Depends(get_meta_session)):
    rows = await session.scalars(select(AppUserMySQL).order_by(AppUserMySQL.username))
    return [member_info(row) for row in rows]


class DeleteMember(BaseModel):
    password: str
    account_id: str


class ManageMember(DeleteMember):
    action: Literal["enable", "disable", "reset"]
    new_password: str = ""


@auth_router.patch("/users/{username}")
async def manage_member(
    username: str,
    body: ManageMember,
    admin: AuthUser = Depends(require_admin),
    session: AsyncSession = Depends(get_meta_session),
):
    target = await verified_member(username, body, admin, session)
    if body.action == "reset":
        if len(body.new_password.strip()) < 8 or len(body.new_password.encode()) > 72:
            raise HTTPException(400, "新密码至少 8 个有效字符，最多 72 字节")
        target.history_id = target.history_id or account_id(target)
        target.password_hash = await asyncio.to_thread(hash_password, body.new_password)
    else:
        target.is_active = body.action == "enable"
    await session.commit()
    audit_logger.info(f"管理员 {admin.username} 操作 {body.action} 账号 {username}")
    return member_info(target)


@auth_router.delete("/users/{username}")
async def delete_member(
    username: str,
    body: DeleteMember,
    admin: AuthUser = Depends(require_admin),
    session: AsyncSession = Depends(get_meta_session),
):
    target = await verified_member(username, body, admin, session)
    await session.delete(target)
    await session.commit()
    audit_logger.info(f"管理员 {admin.username} 删除账号 {username}")
    return {"deleted": True}


async def verified_member(
    username: str,
    body: DeleteMember,
    admin: AuthUser = Depends(require_admin),
    session: AsyncSession = Depends(get_meta_session),
):
    # 锁定操作者及目标。并发互删时必须仍有一名有效管理员存活。
    rows = (
        await session.scalars(
            select(AppUserMySQL)
            .where(AppUserMySQL.username.in_([admin.username, username]))
            .order_by(AppUserMySQL.username)
            .with_for_update()
        )
    ).all()
    members = {row.username: row for row in rows}
    actor = members.get(admin.username)
    if (
        not actor
        or not actor.is_active
        or actor.role != "admin"
        or account_id(actor) != admin.account_id
    ):
        raise HTTPException(401, "管理员账号已变更，请重新登录")
    target = members.get(username)
    if target is actor:
        raise HTTPException(409, "不能在用户管理中操作当前登录账号")
    if not target or account_id(target) != body.account_id:
        raise HTTPException(409, "账号已变更，请重新打开用户管理")
    if not await asyncio.to_thread(verify_password, body.password, actor.password_hash):
        raise HTTPException(403, "管理员密码错误")
    return target


async def _create_account(session: AsyncSession, body: LoginRequest, role: str):
    name = body.username.strip()
    if not re.fullmatch(r"[a-zA-Z0-9_一-龥-]{3,32}", name) or name.lower() in {
        "admin",
        "analyst",
    }:
        raise HTTPException(
            400, "请使用 3–32 位中文、字母、数字、下划线或短横线，避开系统账号名"
        )
    if len(body.password.strip()) < 8 or len(body.password.encode()) > 72:
        raise HTTPException(400, "密码至少 8 个有效字符，最多 72 字节")
    row = AppUserMySQL(
        username=name,
        role=role,
        is_active=True,
        password_hash=await asyncio.to_thread(hash_password, body.password),
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "用户名不可用，请换一个") from None
    return row


class ChangePassword(BaseModel):
    current_password: str
    new_password: str


@auth_router.post("/me/password")
async def change_password(
    body: ChangePassword,
    user: AuthUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_meta_session),
):
    new = body.new_password
    if len(new.strip()) < 12 or len(new.encode()) > 72:
        raise HTTPException(400, "新密码至少 12 个字符，最多 72 字节")
    if not any(c.isalpha() for c in new) or not any(c.isdigit() for c in new):
        raise HTTPException(400, "新密码需同时包含字母和数字")
    if not throttle(("change-password", user.account_id), 6, 300):
        raise HTTPException(429, "尝试过于频繁，请 5 分钟后重试")
    row = await session.get(AppUserMySQL, user.username, with_for_update=True)
    if (
        not row
        or not row.is_active
        or row.role != user.role
        or account_id(row) != user.account_id
    ):
        raise HTTPException(401, "账号已变更，请重新登录")
    if not await asyncio.to_thread(
        verify_password, body.current_password, row.password_hash
    ):
        raise HTTPException(403, "当前密码错误")
    if new == body.current_password:
        raise HTTPException(400, "新密码不能与当前密码相同")
    row.history_id = row.history_id or user.account_id
    row.password_hash = await asyncio.to_thread(hash_password, new)
    await session.commit()
    audit_logger.info(f"用户修改密码成功：username={user.username}")
    return {"changed": True}


class DeleteAccount(BaseModel):
    password: str


@auth_router.delete("/me")
async def delete_account(
    body: DeleteAccount,
    user: AuthUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_meta_session),
):
    # 管理员按相同顺序加锁，阻止并发删除最后两个管理员。
    stmt = select(AppUserMySQL).where(AppUserMySQL.is_active.is_(True))
    if user.is_admin:
        stmt = stmt.where(AppUserMySQL.role == "admin")
    else:
        stmt = stmt.where(AppUserMySQL.username == user.username)
    rows = (
        await session.scalars(stmt.order_by(AppUserMySQL.username).with_for_update())
    ).all()
    row = next(
        (
            r
            for r in rows
            if r.username == user.username
            and r.role == user.role
            and account_id(r) == user.account_id
        ),
        None,
    )
    if not row:
        raise HTTPException(401, "账号已变更")
    if not await asyncio.to_thread(verify_password, body.password, row.password_hash):
        raise HTTPException(403, "当前密码错误")
    if user.is_admin and len(rows) == 1:
        raise HTTPException(409, "不能删除最后一个启用的管理员")
    await session.delete(row)
    await session.commit()
    return {"deleted": True}
