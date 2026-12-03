"""
商品采集脚本入口（M2）

默认走 fixtures 离线样例模式（零网络依赖，可重复执行），
--mode http 切换为真实抓取（必须先配置域名白名单并放好 robots 快照流程）。

采集输出与 data/sample_products.json 同构，可直接链到 M1 管道入库：
    uv run python -m app.scripts.collect_products
    uv run python -m app.scripts.build_product_knowledge -d data/collected_products.json
"""

import argparse
import asyncio
import json
from pathlib import Path

from app.collector.collector import run_collection
from app.collector.config import load_collector_config
from app.collector.fetcher import FileFetcher, HttpFetcher
from app.core.log import logger


async def collect(config, output_path: Path) -> dict:
    """按配置组装 fetcher 并执行一次采集"""

    if config.mode == "fixtures":
        fetcher = FileFetcher(config.fixtures_dir)
    else:
        fetcher = HttpFetcher(config.user_agent)

    try:
        return await run_collection(
            config=config,
            fetcher=fetcher,
            manifest_path=Path("data/collect_manifest.json"),
            output_path=output_path,
        )
    finally:
        close = getattr(fetcher, "close", None)
        if close:
            await close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-c", "--config", default="conf/collector_config.yaml", help="采集配置路径"
    )
    parser.add_argument(
        "-o", "--output", default="data/collected_products.json", help="输出 JSON 路径"
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=None,
        help="覆盖请求间隔秒数（fixtures 调试时可设为 0）",
    )
    args = parser.parse_args()

    config = load_collector_config(args.config)
    if config.mode == "fixtures" and args.interval is not None:
        config.request_interval = args.interval
        config.interval_jitter = 0

    logger.info(f"采集模式: {config.mode}，输出: {args.output}")
    result = asyncio.run(collect(config, Path(args.output)))
    print(json.dumps(result["report"], ensure_ascii=False, indent=2))
