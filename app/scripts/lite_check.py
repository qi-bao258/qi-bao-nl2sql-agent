"""Non-billable deployment checks. Never send a prompt or print credentials."""

from psycopg import AsyncConnection
from sqlalchemy import text

from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.mysql_client_manager import (
    dw_analyst_mysql_client_manager,
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.conf.app_config import app_config
from app.core.workspace_models import load_models
from app.repositories.lite_values import LiteValues


async def readiness():
    result = {}
    async with await AsyncConnection.connect(app_config.checkpoint.url) as conn:
        await conn.execute("SELECT 1 FROM checkpoints LIMIT 1")
    for manager, table in [
        (dw_mysql_client_manager, "fact_order"),
        (dw_analyst_mysql_client_manager, "fact_order"),
        (meta_mysql_client_manager, "app_user"),
    ]:
        async with manager.session_factory() as s:
            await s.execute(text("SELECT 1 FROM " + table + " LIMIT 1"))
        if manager is meta_mysql_client_manager:
            await LiteValues().search("华东")
    embeddings = embedding_client_manager.client
    for name in (
        "column_info_collection",
        "metric_info_collection",
        "sql_example_collection",
    ):
        count = await qdrant_client_manager.client.count(embeddings.namespace + name)
        if not count.count:
            raise RuntimeError("Empty index: " + name)
        result[name] = count.count
    return dict(
        indexes=result,
        embedding=embeddings.model if embeddings.key else "lexical",
        chat_configured=bool(load_models().key),
    )
