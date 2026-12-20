"""Account lifecycle and request-local model regressions, without external services."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request

from app.agent.llm import fast_llm, llm, personal_models
from app.api.routers.auth_router import (
    DeleteAccount,
    LoginRequest,
    delete_account,
    register,
)
from app.api.routers.query_router import model_settings
from app.api.security import (
    AuthUser,
    account_id,
    decode_access_token,
    get_current_user,
    hash_password,
)
from app.clients.mysql_client_manager import meta_mysql_client_manager
from app.models.app_user import AppUserMySQL


def test_registration_and_revocation(monkeypatch):
    monkeypatch.setenv("ALLOW_REGISTRATION", "true")
    db = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), get=AsyncMock())
    body = LoginRequest(username="new_user", password="temporary-pass")
    token = asyncio.run(register(body, db))
    row = db.add.call_args.args[0]
    assert row.role == "analyst" and row.password_hash != body.password
    user = decode_access_token(token.access_token)
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = db
    monkeypatch.setattr(meta_mysql_client_manager, "session_factory", factory)
    db.get.return_value = row
    assert asyncio.run(get_current_user(user)) == user
    db.get.return_value = None
    with pytest.raises(HTTPException) as exc:
        asyncio.run(get_current_user(user))
    assert exc.value.status_code == 401
    db.get.return_value = row
    row.password_hash = hash_password(body.password)
    with pytest.raises(HTTPException):
        asyncio.run(get_current_user(user))
    db.commit.side_effect = IntegrityError("", {}, Exception())
    with pytest.raises(HTTPException) as exc:
        asyncio.run(register(body, db))
    assert exc.value.status_code == 409
    db.rollback.assert_awaited_once()
    monkeypatch.setenv("ALLOW_REGISTRATION", "false")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(register(body, db))
    assert exc.value.status_code == 403


def test_delete_requires_password_and_preserves_admin():
    row = AppUserMySQL(
        username="owner", password_hash=hash_password("temporary-pass"), role="admin"
    )
    user = AuthUser(row.username, row.role, account_id(row))
    db = MagicMock(scalars=AsyncMock(), delete=AsyncMock(), commit=AsyncMock())
    db.scalars.return_value = MagicMock()
    db.scalars.return_value.all.return_value = [row]
    for password, expected in [("wrong", 403), ("temporary-pass", 409)]:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(delete_account(DeleteAccount(password=password), user, db))
        assert exc.value.status_code == expected
    db.delete.assert_not_awaited()
    row.role = user.role = "analyst"
    asyncio.run(delete_account(DeleteAccount(password="temporary-pass"), user, db))
    db.delete.assert_awaited_once_with(row)
    db.commit.assert_awaited_once()


def test_model_endpoint_allowlist(monkeypatch):
    headers = [
        (b"x-model-url", b"https://models.example/v1"),
        (b"x-model-key", b"demo"),
        (b"x-model-name", b"test"),
    ]
    request = Request({"type": "http", "headers": headers})
    monkeypatch.setenv("LLM_ALLOWED_URLS", "")
    with pytest.raises(HTTPException):
        model_settings(request)
    monkeypatch.setenv("LLM_ALLOWED_URLS", "https://models.example/v1")
    assert model_settings(request) == ("https://models.example/v1", "test", "", "demo")


def test_concurrent_personal_model_requests(monkeypatch):
    calls = []

    async def send(self, request, **kwargs):
        model = json.loads(request.content)["model"]
        calls.append((model, request.headers["authorization"]))
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "demo",
                "object": "chat.completion",
                "created": 1,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": model},
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)

    async def ask(name):
        async with personal_models(
            "https://models.example/v1", name, name + "-lite", "demo-" + name
        ):
            await asyncio.sleep(0)
            assert (await llm.ainvoke("hello")).content == name
            assert (await fast_llm.ainvoke("hello")).content == name + "-lite"

    async def run():
        await asyncio.gather(ask("one"), ask("two"))

    asyncio.run(run())
    assert sorted(calls) == [
        (name + suffix, "Bearer demo-" + name)
        for name in ("one", "two")
        for suffix in ("", "-lite")
    ]


def test_admin_workflows(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.dependencies import get_meta_session
    from app.api.routers.auth_router import auth_router
    from app.api.routers.query_router import query_router
    from app.core.workspace_models import endpoints, load_models

    monkeypatch.setenv("SHOPKEEPER_MODEL_DIR", str(tmp_path))
    monkeypatch.setenv("ALLOW_REGISTRATION", "false")
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(query_router)
    owner = AppUserMySQL(
        username="owner",
        role="admin",
        is_active=True,
        password_hash=hash_password("owner-password"),
    )
    principal = AuthUser("owner", "analyst", account_id(owner))
    db = MagicMock(commit=AsyncMock(), scalars=AsyncMock(), delete=AsyncMock())
    app.dependency_overrides[get_current_user] = lambda: principal
    app.dependency_overrides[get_meta_session] = lambda: db
    client = TestClient(app)
    body = dict(username="additional", password="example-pass", role="admin")
    path = "/api/models/workspace"
    headers = {
        "x-model-url": endpoints()[0],
        "x-model-key": "demo-main-key",
        "x-model-name": "main-test",
        "x-model-fast": "fast-test",
        "x-model-fast-key": "demo-fast-key",
    }
    assert client.post("/api/auth/register", json=body).status_code == 403
    assert client.post("/api/auth/users", json=body).status_code == 403
    assert client.get("/api/auth/users").status_code == 403
    assert client.put(path, headers=headers).status_code == 403
    assert client.post(path + "/test", headers=headers).status_code == 403
    assert client.delete(path).status_code == 403

    def remove(name, identity, password="owner-password"):
        return client.request(
            "DELETE",
            "/api/auth/users/" + name,
            json={"account_id": identity, "password": password},
        )

    assert remove("additional", "old").status_code == 403
    principal.role = "admin"
    created = client.post("/api/auth/users", json=body)
    assert created.status_code == 201
    target = db.add.call_args.args[0]
    identity = account_id(target)
    assert created.json() == {
        "username": "additional",
        "role": "admin",
        "active": True,
        "account_id": identity,
    }
    rows = MagicMock()
    rows.__iter__.return_value = [owner, target]
    rows.all.return_value = [owner, target]
    db.scalars.return_value = rows
    assert remove("owner", principal.account_id).status_code == 409
    assert remove("additional", "previous-account").status_code == 409
    assert remove("additional", identity, "example-pass").status_code == 403
    db.delete.assert_not_awaited()
    for action, active in [("disable", False), ("enable", True)]:
        updated = client.patch(
            "/api/auth/users/additional",
            json=dict(action=action, password="owner-password", account_id=identity),
        )
        assert updated.status_code == 200 and updated.json()["active"] is active
    changed = client.patch(
        "/api/auth/users/additional",
        json=dict(
            action="reset",
            password="owner-password",
            account_id=identity,
            new_password="updated-example",
        ),
    )
    assert changed.status_code == 200 and changed.json()["account_id"] != identity
    assert remove("additional", identity).status_code == 409
    identity = changed.json()["account_id"]
    assert remove("additional", identity).status_code == 200
    db.delete.assert_awaited_once_with(target)
    assert db.add.call_args.args[0].role == "admin"
    assert client.get("/api/auth/users").json()[0]["username"] == "owner"
    result = client.put(path, headers=headers)
    assert result.status_code == 200 and result.json()["independentFast"]
    assert "demo-" not in result.text
    assert b"demo-" not in (tmp_path / "defaults.enc").read_bytes()
    assert load_models().fast_key == "demo-fast-key"
    headers.pop("x-model-key")
    headers.pop("x-model-fast-key")
    headers["x-model-reuse"] = "true"
    assert client.put(path, headers=headers).status_code == 200
    assert load_models().key == "demo-main-key"
    assert not load_models().fast_key
    monkeypatch.setenv("LLM_ALLOWED_URLS", "https://other.example/v1")
    headers["x-model-url"] = "https://other.example/v1"
    assert client.put(path, headers=headers).status_code == 400
    assert not client.delete(path).json()["saved"]


@pytest.mark.parametrize("role", ["admin", "analyst"])
def test_change_own_password(role, monkeypatch):
    from app.api.routers.auth_router import ChangePassword, change_password, login

    old, new = "beforeChange123", "afterChange456"
    row = AppUserMySQL(
        username="caseuser", password_hash=hash_password(old), role=role, is_active=True
    )
    user = AuthUser(row.username, role, account_id(row))
    db = MagicMock(
        get=AsyncMock(return_value=row), commit=AsyncMock(), scalars=AsyncMock()
    )
    db.scalars.return_value = MagicMock()
    db.scalars.return_value.first.return_value = row
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = db
    monkeypatch.setattr(meta_mysql_client_manager, "session_factory", factory)

    def change(current, value):
        body = ChangePassword(current_password=current, new_password=value)
        return asyncio.run(change_password(body, user, db))

    for current, value, status in [
        ("wrong", new, 403),
        (old, old, 400),
        (old, "weak123", 400),
        (old, "letterswithoutnumbers", 400),
        (old, "密" * 25 + "123", 400),
    ]:
        with pytest.raises(HTTPException) as err:
            change(current, value)
        assert err.value.status_code == status
    db.commit.assert_not_awaited()
    assert change(old, new) == {"changed": True}
    db.commit.assert_awaited_once()
    assert user.account_id == row.history_id != account_id(row)
    with pytest.raises(HTTPException) as revoked:
        asyncio.run(get_current_user(user))
    assert revoked.value.status_code == 401
    with pytest.raises(HTTPException):
        change(old, new)
    with pytest.raises(HTTPException):
        asyncio.run(login(LoginRequest(username=row.username, password=old), db))
    token = asyncio.run(login(LoginRequest(username=row.username, password=new), db))
    assert token.history_id == user.account_id
    assert token.account_id != user.account_id
