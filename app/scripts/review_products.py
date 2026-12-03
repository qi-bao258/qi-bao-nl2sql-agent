"""
商品知识人工审核入口

对齐管道标为 review 的记录在此人工裁决：
- list    列出待审核记录（id 支持前缀匹配，sha256 太长不必全输）
- approve 放行并指定合法品类：更新真相源 -> 补三层索引 -> 商品名回流取值索引
- reject  排除：只更新真相源状态，不进任何索引

用法：
    uv run python -m app.scripts.review_products list
    uv run python -m app.scripts.review_products approve --id abc123 --category 手机数码
    uv run python -m app.scripts.review_products reject --id abc123
"""

import argparse
import asyncio
import sys

from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.entities.product_knowledge import ProductKnowledge
from app.repositories.es.product_es_repository import ProductESRepository
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.product_meta_repository import ProductMetaRepository
from app.repositories.qdrant.product_qdrant_repository import ProductQdrantRepository
from app.services.product_pipeline_service import ProductPipelineService

# 列表展示时截断的 id 前缀长度，审核操作接受任意更长前缀
_ID_PREFIX_LEN = 16


async def _resolve_id(service: ProductPipelineService, prefix: str) -> str | None:
    """把用户输入的 id（完整或前缀）解析成唯一记录

    前缀命中多条或不命中任何记录时报错提示，绝不模糊裁决。
    """

    records = await service.list_review_records()
    exact = [r for r in records if r.id == prefix]
    if exact:
        return exact[0].id
    matched = [r for r in records if r.id.startswith(prefix)]
    if len(matched) == 1:
        return matched[0].id
    if len(matched) > 1:
        print(f"错误：前缀 {prefix!r} 命中 {len(matched)} 条记录，请输入更长前缀")
    return None


def _print_records(records: list[ProductKnowledge]):
    """紧凑表格展示待审记录"""

    if not records:
        print("当前没有待审核记录（review 状态为空）")
        return
    print(f"待审核记录 {len(records)} 条：")
    print(f"{'id(前16位)':<18}{'名称':<24}{'原始品类':<12}来源")
    for record in records:
        print(
            f"{record.id[:_ID_PREFIX_LEN]:<18}{record.name[:22]:<24}"
            f"{record.category[:10]:<12}{record.source_domain}"
        )


async def run(args) -> int:
    """初始化依赖并执行审核子命令，返回退出码"""

    dw_mysql_client_manager.init()
    meta_mysql_client_manager.init()
    es_client_manager.init()

    try:
        async with (
            meta_mysql_client_manager.session_factory() as meta_session,
            dw_mysql_client_manager.session_factory() as dw_session,
        ):
            # list 不需要 Qdrant/Embedding，按需初始化，避免无谓的客户端连接
            if args.command != "list":
                qdrant_client_manager.init()
                embedding_client_manager.init()

            service = ProductPipelineService(
                product_meta_repository=ProductMetaRepository(meta_session),
                dw_mysql_repository=DWMySQLRepository(dw_session),
                product_qdrant_repository=ProductQdrantRepository(
                    qdrant_client_manager.client
                ),
                value_es_repository=ValueESRepository(es_client_manager.client),
                product_es_repository=ProductESRepository(es_client_manager.client),
                embedding_client=embedding_client_manager.client,
            )

            if args.command == "list":
                records = await service.list_review_records()
                _print_records(records)
                return 0

            product_id = await _resolve_id(service, args.id)
            if product_id is None:
                return 1

            if args.command == "approve":
                entity = await service.decide(
                    product_id, approved=True, category=args.category
                )
                print(f"已放行：{entity.name} -> {entity.category}")
                print("真相源已更新，Qdrant/ES 索引与取值回流已完成，可直接问数")
            else:
                entity = await service.decide(product_id, approved=False)
                print(f"已排除：{entity.name}（{entity.category}），仅留存真相源")
            return 0
    finally:
        await meta_mysql_client_manager.close()
        await dw_mysql_client_manager.close()
        await es_client_manager.close()
        if args.command != "list":
            await qdrant_client_manager.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="商品知识人工审核")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出待审核记录")

    approve = sub.add_parser("approve", help="放行并指定合法品类")
    approve.add_argument("--id", required=True, help="记录 id，支持唯一前缀")
    approve.add_argument("--category", required=True, help="对齐目标品类（DW 枚举）")

    reject = sub.add_parser("reject", help="排除该记录")
    reject.add_argument("--id", required=True, help="记录 id，支持唯一前缀")

    args = parser.parse_args()
    try:
        return asyncio.run(run(args))
    except ValueError as e:
        # 审核裁决的业务校验失败（非法品类/非法状态），直接给出可读原因
        print(f"错误：{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
