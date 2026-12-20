"""Encrypted per-installation model overrides. Do not put credentials in graph state."""

import json
import os
import tempfile
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from app.conf.app_config import app_config


class WorkspaceModels(NamedTuple):
    url: str
    model: str
    fast: str
    key: str
    fast_key: str = ""
    revision: str = ""


def endpoints():
    urls = [app_config.llm.base_url.rstrip("/")]
    for url in os.getenv("LLM_ALLOWED_URLS", "").split(","):
        url = url.strip().rstrip("/")
        if url.startswith("https://") and url not in urls:
            urls.append(url)
    return urls


def directory():
    return Path(
        os.getenv("SHOPKEEPER_MODEL_DIR") or Path.home() / ".shopkeeper" / "models"
    )


def load_models():
    cfg = app_config.llm
    root = directory()
    try:
        data = (root / "defaults.enc").read_bytes()
    except FileNotFoundError:
        return WorkspaceModels(
            endpoints()[0], cfg.model_name, cfg.fast_model, cfg.api_key
        )
    try:
        plain = Fernet((root / "master.key").read_bytes()).decrypt(data)
        settings = WorkspaceModels(**json.loads(plain))
    except (OSError, InvalidToken, ValueError, TypeError):
        raise HTTPException(
            503, "模型配置不可读，请管理员检查密钥文件或恢复环境配置"
        ) from None
    if settings.url not in endpoints():
        raise HTTPException(503, "已保存的服务地址未获授权，请管理员恢复环境配置")
    return settings


def save_models(settings: WorkspaceModels):
    save_encrypted("defaults.enc", settings._replace(revision=uuid4().hex)._asdict())


def save_encrypted(filename: str, data: dict):
    root = directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_path = root / "master.key"
    try:
        with os.fdopen(
            os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as f:
            f.write(Fernet.generate_key())
    except FileExistsError:
        pass
    cipher = Fernet(key_path.read_bytes())
    encrypted = cipher.encrypt(json.dumps(data).encode())
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
        f.write(encrypted)
    try:
        os.replace(f.name, root / filename)
    finally:
        Path(f.name).unlink(missing_ok=True)
