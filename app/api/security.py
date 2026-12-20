"""
API 鉴权与用户身份

2026-12-02 生产化改造（评审方案 M3）：
- 接口主门禁从「静态共享 API Key」升级为「用户名密码登录 + JWT」
- JWT 携带 username/role 声明，是数据权限（M4 角色视图）的载体
- 凭证校验失败统一 401，并写审计日志（谁、何时、失败原因）
- 生产环境（APP_ENV=prod）缺少 JWT_SECRET 时由 lifespan 拒绝启动（fail-closed）

安全要点：
- 密码使用 bcrypt 加盐哈希存储，不落明文
- JWT 用 HS256 签名，令牌有效期由配置控制（默认 24h）
- 令牌解析失败/过期/用户不存在一律 401，不区分具体原因（避免枚举探测）
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.conf.app_config import app_config
from app.core.audit import audit_logger
from app.models.app_user import AppUserMySQL

# HTTPBearer 只负责从 Authorization: Bearer <token> 提取令牌；
# auto_error=False 表示缺失时走我们的自定义 401 路径（可写审计），而不是库默认报错
_bearer_scheme = HTTPBearer(auto_error=False)

# 允许的角色清单：新增角色必须先在 dw_roles.sql 里配好对应 schema 与账号
VALID_ROLES = ("admin", "analyst")


@dataclass
class AuthUser:
    """通过鉴权的当前用户，路由层与权限层共用"""

    username: str
    role: str
    account_id: str = ""
    history_id: str | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def hash_password(plain: str) -> str:
    """生成 bcrypt 密码哈希（自动含盐），存库只存哈希"""

    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, password_hash: str) -> bool:
    """校验明文密码与存储的 bcrypt 哈希是否匹配"""

    try:
        return bcrypt.checkpw(plain.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        # 哈希格式非法（手工改库等）按密码错误处理，不向调用方暴露细节
        return False


# 每个进程只创建一次开发密钥，签发和验证必须使用同一值。
_DEV_SECRET = secrets.token_urlsafe(48)


def account_id(row: AppUserMySQL) -> str:
    # bcrypt 的随机盐随账号重建而改变，无需额外的迁移表。
    return hashlib.sha256(row.password_hash[:29].encode()).hexdigest()[:32]


def _get_jwt_secret() -> str:
    """取 JWT 签名密钥；dev 未配置时用进程内随机密钥（重启即失效）"""

    if app_config.api.jwt_secret:
        return app_config.api.jwt_secret
    if app_config.api.env == "prod":
        # lifespan 已做 fail-closed，这里是防御性兜底
        raise RuntimeError("生产环境缺少 JWT_SECRET")
    # 每个进程独立随机密钥：dev 下可接受，代价是重启后旧令牌全部失效
    return _DEV_SECRET


def create_access_token(username: str, role: str, identity: str = "") -> str:
    """签发访问令牌：声明 username/role/过期时间"""

    now = datetime.now(timezone.utc)
    payload = {
        "sub": username,
        "aid": identity,
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=app_config.api.jwt_expire_hours),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm="HS256")


def decode_access_token(token: str) -> AuthUser:
    """解析并校验令牌，任何失败统一抛 401"""

    credentials_exception = HTTPException(
        status_code=401, detail="登录状态无效或已过期"
    )
    try:
        payload = jwt.decode(token, _get_jwt_secret(), algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise credentials_exception
    except jwt.InvalidTokenError:
        raise credentials_exception

    username = payload.get("sub")
    role = payload.get("role")
    if not username or role not in VALID_ROLES:
        raise credentials_exception
    return AuthUser(username=username, role=role, account_id=payload.get("aid", ""))


async def read_bearer(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> AuthUser:
    """FastAPI 依赖：从 Authorization 头解析当前用户，失败统一 401 并写审计"""

    if credentials is None or not credentials.credentials:
        audit_logger.warning("认证失败：缺少 Bearer 令牌")
        raise HTTPException(status_code=401, detail="未登录或令牌缺失")
    try:
        return decode_access_token(credentials.credentials)
    except HTTPException:
        audit_logger.warning("认证失败：令牌无效或已过期")
        raise


async def get_current_user(user: AuthUser = Depends(read_bearer)) -> AuthUser:
    from app.clients.mysql_client_manager import meta_mysql_client_manager

    async with meta_mysql_client_manager.session_factory() as session:
        row = await session.get(AppUserMySQL, user.username)
        if (
            not row
            or not row.is_active
            or row.role != user.role
            or user.account_id != account_id(row)
        ):
            raise HTTPException(401, "账号已变更，请重新登录")
        user.history_id = row.history_id
    return user


async def require_admin(
    user: AuthUser = Depends(get_current_user),
) -> AuthUser:
    """FastAPI 依赖：仅 admin 角色可通过，用于采集入库等高危操作"""

    if not user.is_admin:
        audit_logger.warning(
            f"权限拒绝：{user.username}（{user.role}）尝试访问管理员接口"
        )
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user
