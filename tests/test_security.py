"""
API 鉴权单元测试（2026-12-02 JWT 改造后）

直接调用 security 模块的函数与依赖，不启动完整应用（避免 lifespan
初始化外部连接）。覆盖：
- 密码哈希（bcrypt 加盐、错误密码、非法哈希格式）
- JWT 签发/解析（正常、过期、签名篡改、角色非法）
- get_current_user / require_admin 依赖行为
运行：uv run pytest tests/test_security.py -v
"""

import asyncio

import pytest
from fastapi import HTTPException

from app.api.security import (
    AuthUser,
    create_access_token,
    decode_access_token,
    get_current_user,
    hash_password,
    require_admin,
    verify_password,
)
from app.conf.app_config import app_config

# ---------- 密码哈希 ----------


def test_password_hash_roundtrip():
    """正确密码通过校验，错误密码不通过"""

    hashed = hash_password("s3cret-密码")
    assert hashed != "s3cret-密码"  # 不存明文
    assert hashed.startswith("$2")  # bcrypt 格式
    assert verify_password("s3cret-密码", hashed)
    assert not verify_password("wrong", hashed)


def test_password_hash_unique_salt():
    """同一密码两次哈希产生不同盐值，避免彩虹表比对"""

    assert hash_password("same") != hash_password("same")


def test_verify_password_with_corrupted_hash():
    """非法哈希格式按密码不匹配处理，不抛异常"""

    assert not verify_password("any", "not-a-bcrypt-hash")


# ---------- JWT 签发与解析 ----------


def test_jwt_roundtrip():
    """签发的令牌可解析回 username 与角色"""

    token = create_access_token("alice", "analyst")
    user = decode_access_token(token)
    assert user.username == "alice"
    assert user.role == "analyst"
    assert user.is_admin is False


def test_jwt_admin_role_flag():
    """admin 角色携带管理员标记"""

    user = decode_access_token(create_access_token("root", "admin"))
    assert user.is_admin is True


def test_jwt_expired_token_rejected(monkeypatch):
    """过期令牌必须被拒绝（401）"""

    from datetime import datetime, timedelta, timezone

    import jwt as pyjwt

    monkeypatch.setattr(app_config.api, "jwt_secret", "test-secret")
    now = datetime.now(timezone.utc)
    payload = {
        "sub": "alice",
        "role": "analyst",
        "iat": now - timedelta(hours=25),
        "exp": now - timedelta(hours=1),
    }
    token = pyjwt.encode(payload, "test-secret", algorithm="HS256")
    with pytest.raises(HTTPException) as exc_info:
        decode_access_token(token)
    assert exc_info.value.status_code == 401


def test_jwt_tampered_signature_rejected(monkeypatch):
    """签名被篡改的令牌必须被拒绝"""

    monkeypatch.setattr(app_config.api, "jwt_secret", "test-secret")
    token = create_access_token("alice", "analyst")
    with pytest.raises(HTTPException) as exc_info:
        decode_access_token(token[:-4] + "AAAA")
    assert exc_info.value.status_code == 401


@pytest.mark.parametrize("role", ["superuser", "", None])
def test_jwt_unknown_role_rejected(monkeypatch, role):
    """白名单之外的角色声明一律拒绝，防止越权伪造"""

    from datetime import datetime, timedelta, timezone

    import jwt as pyjwt

    monkeypatch.setattr(app_config.api, "jwt_secret", "test-secret")
    now = datetime.now(timezone.utc)
    payload = {
        "sub": "mallory",
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    token = pyjwt.encode(payload, "test-secret", algorithm="HS256")
    with pytest.raises(HTTPException) as exc_info:
        decode_access_token(token)
    assert exc_info.value.status_code == 401


# ---------- FastAPI 依赖行为 ----------


def test_get_current_user_missing_credentials(monkeypatch):
    """缺少 Bearer 凭证返回 401"""

    monkeypatch.setattr(app_config.api, "jwt_secret", "test-secret")

    class FakeCredentials:
        credentials = None

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(get_current_user(credentials=FakeCredentials()))
    assert exc_info.value.status_code == 401


def test_get_current_user_valid_token(monkeypatch):
    """有效令牌解析出用户"""

    monkeypatch.setattr(app_config.api, "jwt_secret", "test-secret")
    token = create_access_token("bob", "analyst")

    class FakeCredentials:
        credentials = token

    user = asyncio.run(get_current_user(credentials=FakeCredentials()))
    assert user.username == "bob"


def test_require_admin_denies_analyst():
    """analyst 角色访问管理员接口被 403 拒绝"""

    analyst = AuthUser(username="bob", role="analyst")
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(require_admin(user=analyst))
    assert exc_info.value.status_code == 403


def test_require_admin_allows_admin():
    """admin 角色通过"""

    admin = AuthUser(username="root", role="admin")
    assert asyncio.run(require_admin(user=admin)).is_admin
