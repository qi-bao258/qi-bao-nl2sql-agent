"""
NL2SQL 评测回归运行器

基于 evals/nl2sql_cases.jsonl 的评测用例，逐条走完整问数 Agent 链路
（关键词 -> 四路召回 -> 过滤合并 -> 生成/校验/修正 SQL -> 执行），
把 Agent 生成的 SQL 执行结果与期望 SQL 的执行结果做对比，输出：

- 通过/失败统计（结果集合匹配为准，SQL 文本规范化匹配为辅助指标）
- 失败样例：Agent 生成的 SQL、期望 SQL、缺失/多出的结果行
- 差异摘要，并写入 JSON 报告供回归追踪

用法：
  uv run python -m app.scripts.run_eval                          # 全量
  uv run python -m app.scripts.run_eval --limit 5                # 冒烟
  uv run python -m app.scripts.run_eval --tags 退款,渠道         # 按标签过滤
  uv run python -m app.scripts.run_eval --retry-report PATH      # 只重跑上次报告里的 fail/error 用例
  uv run python -m app.scripts.run_eval --concurrency 3          # 并发度

对比口径说明：
- 主判定 bag_match：把结果行按（列名排序后的取值元组）规范化后做多重集合比较，
  列别名差异、行顺序差异不影响判定
- 辅助指标 ordered_match：对标注 order_sensitive 的用例额外比较行顺序
- 辅助指标 sql_match：SQL 经 sqlglot 规范化（方言、大小写、空白）后的文本一致
"""

import argparse
import asyncio
import json
import time
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import sqlglot
from sqlglot.errors import ParseError

from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.core.log import logger
from app.repositories.es.product_es_repository import ProductESRepository
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository
from app.repositories.qdrant.product_qdrant_repository import ProductQdrantRepository
from app.services.query_service import QueryService

DEFAULT_CASES = Path("evals/nl2sql_cases.jsonl")
DEFAULT_REPORT_DIR = Path("evals/reports")


def load_cases(path: Path, limit: int | None = None, tags: list[str] | None = None) -> list[dict]:
    """加载评测用例；支持按标签过滤与数量截断（冒烟用）"""
    cases = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            case = json.loads(line)
            for field in ("id", "question", "expected_sql", "tags", "order_sensitive"):
                if field not in case:
                    raise ValueError(f"评测用例缺少字段 {field}: {case}")
            if tags and not any(tag in case["tags"] for tag in tags):
                continue
            cases.append(case)
    if limit:
        cases = cases[:limit]
    return cases


def normalize_value(value):
    """结果值规范化：Decimal 转 float 并统一精度，消除浮点/精度噪声"""
    if isinstance(value, Decimal):
        return round(float(value), 4)
    if isinstance(value, float):
        return round(value, 4)
    return value


def canonical_row(row: dict) -> tuple:
    """把一行结果规范化为「取值多重集合」

    按列名排序无法消除别名差异：中英文别名排序不同会导致
    同值的行被判为不同（如 product_count/商品总数）。
    因此这里直接对行内取值排序——列顺序与列名完全不影响比较，
    一行 (华东, 1277137.5) 与别名后的 (1277137.5, 华东) 等价。
    """
    values = [normalize_value(v) for v in row.values()]
    return tuple(sorted(values, key=lambda v: (type(v).__name__, str(v))))


def _bag(rows: list[dict]) -> Counter:
    """结果集多重集合（字符串序列化后可哈希可比较）"""
    return Counter(str(canonical_row(row)) for row in rows)


def compare_results(expected: list[dict], actual: list[dict]) -> dict:
    """对比期望结果与实际结果，返回差异详情"""
    expected_bag = _bag(expected)
    actual_bag = _bag(actual)
    missing = list((expected_bag - actual_bag).elements())
    extra = list((actual_bag - expected_bag).elements())
    return {
        "bag_match": not missing and not extra,
        "ordered_match": [str(r) for r in map(canonical_row, expected)]
        == [str(r) for r in map(canonical_row, actual)],
        "missing": missing[:5],
        "extra": extra[:5],
        "missing_count": sum((expected_bag - actual_bag).values()),
        "extra_count": sum((actual_bag - expected_bag).values()),
    }


def normalize_sql(sql: str) -> str:
    """SQL 文本规范化：经 sqlglot 解析后按 MySQL 方言重新序列化，抹平空白/大小写差异"""
    try:
        parsed = sqlglot.parse_one(sql, read="mysql")
        return parsed.sql(dialect="mysql").lower()
    except ParseError:
        # 解析失败时退化为朴素规范化，至少能比文本
        return " ".join(sql.split()).lower()


async def run_one_case(case: dict, service_factory, semaphore: asyncio.Semaphore) -> dict:
    """执行单个评测用例：走完整问数链路并对比结果"""
    async with semaphore:
        result = {
            "id": case["id"],
            "question": case["question"],
            "tags": case["tags"],
            "status": "error",
            "agent_sql": None,
            "sql_match": False,
            "bag_match": False,
            "ordered_match": False,
            "expected_rows": None,
            "actual_rows": None,
            "diff": None,
            "elapsed_ms": None,
            "reason": None,
        }
        start = time.monotonic()
        events: list[dict] = []
        try:
            service, dw_repository, close_sessions = await service_factory()
            try:
                # 每个用例独立 thread_id，保证互不串记忆
                events, final_state = await service.ask(
                    case["question"], thread_id=f"eval-{case['id']}"
                )

                agent_sql = final_state.get("sql")
                actual_rows = final_state.get("query_result") or []

                if agent_sql:
                    # 期望结果由期望 SQL 现场执行得出，保证与 fixtures 数据永远一致
                    expected_rows = await dw_repository.run(case["expected_sql"])
                    comparison = compare_results(expected_rows, actual_rows)
                    result.update(
                        {
                            "agent_sql": agent_sql,
                            "sql_match": normalize_sql(agent_sql)
                            == normalize_sql(case["expected_sql"]),
                            "bag_match": comparison["bag_match"],
                            "ordered_match": comparison["ordered_match"]
                            if case["order_sensitive"]
                            else None,
                            "expected_rows": len(expected_rows),
                            "actual_rows": len(actual_rows),
                            "diff": comparison,
                            "status": "pass" if comparison["bag_match"] else "fail",
                        }
                    )
                else:
                    error_events = [e for e in events if e.get("type") == "error"]
                    result["reason"] = (
                        error_events[-1].get("message")
                        if error_events
                        else "链路未产出 SQL"
                    )
            finally:
                await close_sessions()
        except Exception as e:
            logger.exception(f"评测用例 {case['id']} 执行异常")
            result["reason"] = f"评测执行异常：{e}"
        result["elapsed_ms"] = int((time.monotonic() - start) * 1000)
        return result


async def main() -> int:
    parser = argparse.ArgumentParser(description="NL2SQL 评测回归运行器")
    parser.add_argument("-c", "--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 条（冒烟）")
    parser.add_argument("--tags", default=None, help="逗号分隔的标签过滤，如：退款,渠道")
    parser.add_argument(
        "--retry-report",
        default=None,
        help="指定上一次评测报告 JSON，只重跑其中 fail/error 状态的用例（省额度）",
    )
    parser.add_argument("--concurrency", type=int, default=3, help="并发评测数")
    parser.add_argument(
        "--report-dir", default=str(DEFAULT_REPORT_DIR), help="评测报告输出目录"
    )
    args = parser.parse_args()

    tags = [t.strip() for t in args.tags.split(",")] if args.tags else None
    cases = load_cases(Path(args.cases), limit=args.limit, tags=tags)

    if args.retry_report:
        report = json.loads(Path(args.retry_report).read_text(encoding="utf-8"))
        retry_ids = {
            r["id"] for r in report["results"] if r["status"] in ("fail", "error")
        }
        cases = [c for c in cases if c["id"] in retry_ids]
        print(f"从报告 {args.retry_report} 提取待重试用例 {len(cases)} 条")
    print(f"加载评测用例 {len(cases)} 条（并发 {args.concurrency}）")

    # 初始化全部外部依赖客户端（评测复用生产链路的真实召回与执行环境）
    meta_mysql_client_manager.init()
    dw_mysql_client_manager.init()
    qdrant_client_manager.init()
    embedding_client_manager.init()
    es_client_manager.init()

    async def create_service():
        """创建一次用例执行所需的独立会话与 QueryService

        返回 (service, dw_repository, close) 三元组：close 是本次调用的
        专属会话关闭协程，多个用例并发执行时互不干扰。
        """
        meta_session = meta_mysql_client_manager.session_factory()
        dw_session = dw_mysql_client_manager.session_factory()
        meta_ctx = await meta_session.__aenter__()
        dw_ctx = await dw_session.__aenter__()

        async def close():
            for session in (meta_session, dw_session):
                await session.__aexit__(None, None, None)

        meta_repository = MetaMySQLRepository(meta_ctx)
        dw_repository = DWMySQLRepository(dw_ctx)
        service = QueryService(
            meta_mysql_repository=meta_repository,
            embedding_client=embedding_client_manager.client,
            dw_mysql_repository=dw_repository,
            column_qdrant_repository=ColumnQdrantRepository(
                qdrant_client_manager.client
            ),
            metric_qdrant_repository=MetricQdrantRepository(
                qdrant_client_manager.client
            ),
            value_es_repository=ValueESRepository(es_client_manager.client),
            product_qdrant_repository=ProductQdrantRepository(
                qdrant_client_manager.client
            ),
            product_es_repository=ProductESRepository(es_client_manager.client),
        )
        return service, dw_repository, close

    semaphore = asyncio.Semaphore(args.concurrency)
    tasks = [run_one_case(case, create_service, semaphore) for case in cases]
    results = []
    done = 0
    for task in asyncio.as_completed(tasks):
        result = await task
        results.append(result)
        done += 1
        marker = "PASS" if result["status"] == "pass" else result["status"].upper()
        print(f"[{done}/{len(cases)}] {marker} {result['id']} ({result['elapsed_ms']}ms)")

    # 汇总统计
    passed = [r for r in results if r["status"] == "pass"]
    failed = [r for r in results if r["status"] == "fail"]
    errored = [r for r in results if r["status"] == "error"]
    sql_match_count = sum(1 for r in results if r["sql_match"])
    ordered_match_count = sum(
        1 for r in results if r["ordered_match"] is True
    )
    order_sensitive_count = sum(1 for r in results if r["ordered_match"] is not None)

    print("\n===== 评测汇总 =====")
    print(f"总数 {len(results)} | 通过 {len(passed)} | 失败 {len(failed)} | 错误 {len(errored)}")
    print(
        f"通过率 {len(passed) / len(results) * 100:.1f}% | "
        f"SQL 文本一致 {sql_match_count} | "
        f"有序匹配 {ordered_match_count}/{order_sensitive_count}"
    )
    tag_stats: dict[str, Counter] = {}
    for r in results:
        for tag in r["tags"]:
            tag_stats.setdefault(tag, Counter())[r["status"]] += 1
    for tag, stats in sorted(tag_stats.items()):
        total = sum(stats.values())
        print(f"  [{tag}] {stats.get('pass', 0)}/{total} 通过")

    if failed or errored:
        print("\n===== 失败样例 =====")
        for r in (failed + errored)[:10]:
            print(f"\n--- {r['id']}（{r['question']}）status={r['status']}")
            if r["reason"]:
                print(f"  原因: {r['reason']}")
            if r["agent_sql"]:
                print(f"  Agent SQL : {r['agent_sql']}")
                print(f"  期望 SQL  : {[c for c in cases if c['id'] == r['id']][0]['expected_sql']}")
            diff = r.get("diff") or {}
            if diff.get("missing_count") or diff.get("extra_count"):
                print(
                    f"  差异: 缺失 {diff.get('missing_count')} 行 / 多出 {diff.get('extra_count')} 行"
                )
                for row in diff.get("missing", [])[:3]:
                    print(f"    - 缺失: {row}")
                for row in diff.get("extra", [])[:3]:
                    print(f"    + 多出: {row}")

    # 写 JSON 报告供回归追踪
    report_dir = Path(args.report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"eval_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    report = {
        "generated_at": datetime.now().isoformat(),
        "total": len(results),
        "passed": len(passed),
        "failed": len(failed),
        "errored": len(errored),
        "pass_rate": round(len(passed) / len(results) * 100, 2) if results else 0,
        "sql_match": sql_match_count,
        "ordered_match": ordered_match_count,
        "order_sensitive_total": order_sensitive_count,
        "results": results,
    }
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n报告已写入 {report_path}")

    # 关闭客户端（embedding 是 TEI HTTP 客户端，随进程退出即可，无需显式关闭）
    await meta_mysql_client_manager.close()
    await dw_mysql_client_manager.close()
    await qdrant_client_manager.close()
    await es_client_manager.close()
    # 有失败时以非零码退出，便于 CI 门禁
    return 1 if (failed or errored) else 0


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    raise SystemExit(exit_code)
