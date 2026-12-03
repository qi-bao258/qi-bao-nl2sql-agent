"""
知识库更新服务：一键触发 采集 -> 管道入库 的后台作业编排

采集器（M2）与商品管道（M1）通过 JSON 文件解耦，本服务把它们串成
一次可由 API 触发的后台作业，并维护可轮询的作业状态。

并发控制：单进程部署下用 asyncio.Lock 保证同一时刻至多一个采集作业；
若未来多 worker 部署，需要换成分布式锁（如 Redis SETNX），当前不引入。
"""

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from app.agent.llm import llm
from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.collector.collector import run_collection
from app.collector.config import load_collector_config
from app.collector.fetcher import FileFetcher, HttpFetcher
from app.core.log import logger
from app.pipeline.alignment import LLMCategoryAligner
from app.repositories.es.product_es_repository import ProductESRepository
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.product_meta_repository import ProductMetaRepository
from app.repositories.qdrant.product_qdrant_repository import ProductQdrantRepository
from app.services.product_pipeline_service import ProductPipelineService

# 采集输出与 manifest 断点文件路径，与脚本入口保持一致
COLLECT_OUTPUT_PATH = Path("data/collected_products.json")
COLLECT_MANIFEST_PATH = Path("data/collect_manifest.json")

# 后台任务引用：asyncio.create_task 的返回值若不持有会被垃圾回收中断
_collect_task: asyncio.Task | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class CollectService:
    """知识库更新作业的状态机与执行编排"""

    def __init__(self):
        self._lock = asyncio.Lock()
        self._state: dict = {
            "status": "idle",  # idle | running | success | failed
            "started_at": None,
            "finished_at": None,
            # stages.collect = 采集报告；stages.pipeline = 管道报告（成功后填充）
            "stages": {},
            "error": None,
        }

    @property
    def state(self) -> dict:
        """当前作业状态快照，供状态轮询接口直接返回"""
        return self._state

    async def trigger(self) -> tuple[bool, dict]:
        """尝试启动一次采集作业

        返回 (是否成功启动, 当前状态)。已有作业运行时返回 (False, 状态)，
        由路由层转成 409，避免并发触发重复采集。
        """

        global _collect_task
        async with self._lock:
            if self._state["status"] == "running":
                return False, self._state
            self._state = {
                "status": "running",
                "started_at": _now(),
                "finished_at": None,
                "stages": {},
                "error": None,
            }
            _collect_task = asyncio.create_task(self._run_job())
        logger.info("知识库更新作业已启动")
        return True, self._state

    async def _run_job(self):
        """串行执行两个阶段：采集落盘 -> 管道入库；异常统一收敛为 failed"""

        try:
            collect_report = await self._stage_collect()
            self._state["stages"]["collect"] = collect_report

            pipeline_report = await self._stage_pipeline()
            self._state["stages"]["pipeline"] = pipeline_report

            self._state["status"] = "success"
            logger.info(f"知识库更新作业完成：{self._state['stages']}")
        except Exception as e:  # noqa: BLE001 作业边界统一兜底
            logger.exception(f"知识库更新作业失败: {e}")
            self._state["status"] = "failed"
            self._state["error"] = str(e)
        finally:
            self._state["finished_at"] = _now()

    async def _stage_collect(self) -> dict:
        """阶段一：按 collector 配置执行一次采集并落盘 JSON"""

        config = load_collector_config()
        if config.mode == "fixtures":
            fetcher = FileFetcher(config.fixtures_dir)
        else:
            fetcher = HttpFetcher(config.user_agent)

        try:
            result = await run_collection(
                config=config,
                fetcher=fetcher,
                manifest_path=COLLECT_MANIFEST_PATH,
                output_path=COLLECT_OUTPUT_PATH,
            )
        finally:
            close = getattr(fetcher, "close", None)
            if close:
                await close()
        return result["report"]

    async def _stage_pipeline(self) -> dict:
        """阶段二：对采集产物执行清洗 去重 对齐 分层入库

        依赖与 app.scripts.build_product_knowledge 保持一致；
        Session 在作业内独立创建，不与请求级依赖共享。
        """

        async with (
            meta_mysql_client_manager.session_factory() as meta_session,
            dw_mysql_client_manager.session_factory() as dw_session,
        ):
            pipeline = ProductPipelineService(
                product_meta_repository=ProductMetaRepository(meta_session),
                dw_mysql_repository=DWMySQLRepository(dw_session),
                product_qdrant_repository=ProductQdrantRepository(
                    qdrant_client_manager.client
                ),
                value_es_repository=ValueESRepository(es_client_manager.client),
                product_es_repository=ProductESRepository(es_client_manager.client),
                embedding_client=embedding_client_manager.client,
                category_aligner=LLMCategoryAligner(llm),
            )
            return await pipeline.run(COLLECT_OUTPUT_PATH)


collect_service = CollectService()
