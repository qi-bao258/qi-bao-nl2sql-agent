"""
商品知识管道脚本入口

M1 阶段的商品数据入库执行入口，仿 build_meta_knowledge.py 的分层：
这里只做命令行解析 客户端初始化和依赖组装，真正的管道流程
（清洗 去重 对齐 分层入库）在 ProductPipelineService 中。

用法：
    uv run python -m app.scripts.build_product_knowledge -d data/sample_products.json
"""

import argparse
import asyncio
import json
from pathlib import Path

from app.agent.llm import llm
from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.pipeline.alignment import LLMCategoryAligner
from app.repositories.es.product_es_repository import ProductESRepository
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.product_meta_repository import ProductMetaRepository
from app.repositories.qdrant.product_qdrant_repository import ProductQdrantRepository
from app.services.product_pipeline_service import ProductPipelineService


async def build(sample_data_path: Path):
    """初始化依赖并执行一次商品知识管道构建"""

    dw_mysql_client_manager.init()
    meta_mysql_client_manager.init()
    qdrant_client_manager.init()
    embedding_client_manager.init()
    es_client_manager.init()

    async with (
        meta_mysql_client_manager.session_factory() as meta_session,
        dw_mysql_client_manager.session_factory() as dw_session,
    ):
        product_pipeline_service = ProductPipelineService(
            product_meta_repository=ProductMetaRepository(meta_session),
            dw_mysql_repository=DWMySQLRepository(dw_session),
            product_qdrant_repository=ProductQdrantRepository(
                qdrant_client_manager.client
            ),
            value_es_repository=ValueESRepository(es_client_manager.client),
            product_es_repository=ProductESRepository(es_client_manager.client),
            embedding_client=embedding_client_manager.client,
            # M3：接入 LLM 品类自动对齐，低置信记录进人工审核清单
            category_aligner=LLMCategoryAligner(llm),
        )

        report = await product_pipeline_service.run(sample_data_path)

    # 报告以 JSON 输出，便于验收时归档比对
    print(json.dumps(report, ensure_ascii=False, indent=2))

    await meta_mysql_client_manager.close()
    await dw_mysql_client_manager.close()
    await qdrant_client_manager.close()
    await es_client_manager.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-d",
        "--data",
        default="data/sample_products.json",
        help="商品样例数据 JSON 路径",
    )
    args = parser.parse_args()

    asyncio.run(build(Path(args.data)))
