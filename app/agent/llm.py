"""按请求选择模型，密钥不进入 LangGraph 状态、配置和检查点。"""

from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import lru_cache

import httpx
from langchain.chat_models import init_chat_model
from langchain_core.runnables import RunnableLambda

from app.conf.app_config import app_config


def _model(name: str, **options):
    return init_chat_model(
        model=name,
        model_provider="openai",
        temperature=0,
        timeout=app_config.llm.timeout,
        max_retries=app_config.llm.max_retries,
        **options,
    )


@lru_cache(maxsize=2)
def default_model(name: str):
    return _model(
        name, api_key=app_config.llm.api_key, base_url=app_config.llm.base_url
    )


_current: ContextVar[tuple | None] = ContextVar("request_models", default=None)


@asynccontextmanager
async def personal_models(url: str, name: str, fast: str, key: str, fast_key: str = ""):
    async with httpx.AsyncClient(
        follow_redirects=False, timeout=app_config.llm.timeout
    ) as client:
        options = dict(api_key=key, base_url=url, http_async_client=client)
        main = _model(name, **options)
        quick = main
        if (fast and fast != name) or fast_key:
            quick = _model(fast or name, **{**options, "api_key": fast_key or key})
        token = _current.set((main, quick))
        try:
            yield main, quick
        finally:
            _current.reset(token)


def _route(fast: bool):
    async def invoke(value, config):
        models = _current.get()
        if models is None:
            cfg = app_config.llm
            name = (cfg.fast_model.strip() if fast else "") or cfg.model_name
            return await default_model(name).ainvoke(value, config=config)
        try:
            return await models[int(fast)].ainvoke(value, config=config)
        except Exception:
            # 供应商的错误正文可能包含密钥片段。
            raise RuntimeError("模型请求失败，请检查模型设置") from None

    return RunnableLambda(invoke)


llm = _route(False)
fast_llm = _route(True)
