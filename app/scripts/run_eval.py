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
  uv run python -m app.scripts.run_eval --replay-report PATH     # 从已保存 SQL 只读复核结果
  uv run python -m app.scripts.run_eval --concurrency 3          # 并发度

对比口径说明：
- bag_match 比较结果多重集合，要求同一列的对应关系在所有行保持一致。
- 标注 order_sensitive 的用例必须同时满足 ordered_match。可验证的展示差异单独记录。
- 辅助指标 sql_match：SQL 经 sqlglot 规范化（方言、大小写、空白）后的文本一致
"""

import argparse
import asyncio
import json
import re
import time
from collections import Counter
from datetime import datetime
from decimal import Decimal
from itertools import permutations
from math import ceil
from pathlib import Path
from statistics import median

import sqlglot
from sqlglot.errors import ParseError

from app.agent.graph import graph_builder
from app.clients.embedding_client_manager import embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import (
    dw_mysql_client_manager,
    meta_mysql_client_manager,
)
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.conf.app_config import app_config
from app.core.log import logger
from app.core.model_usage import ModelUsage
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository
from app.services.query_service import QueryService

DEFAULT_CASES = Path("evals/nl2sql_cases.jsonl")
DEFAULT_REPORT_DIR = Path("evals/reports")


def load_cases(
    path: Path, limit: int | None = None, tags: list[str] | None = None
) -> list[dict]:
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
        value = float(value)
    if isinstance(value, float):
        rounded = round(value, 4)
        return int(rounded) if rounded.is_integer() else rounded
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


def consistent_columns(expected, actual, ordered=False):
    """别名可不同，但所有行必须使用同一种列对应关系。"""
    if not expected or not actual:
        return not expected and not actual
    keys = tuple(expected[0])
    other = tuple(actual[0])
    if len(keys) != len(other):
        return False

    def rows(records, columns):
        values = [
            tuple(normalize_value(row[key]) for key in columns) for row in records
        ]
        return values if ordered else Counter(values)

    reference = rows(expected, keys)
    if set(keys) == set(other):
        return rows(actual, keys) == reference
    # 评测集通常仅 1～3 列。宽表只接受同序或同名，避免阶乘开销。
    choices = permutations(other) if len(other) <= 6 else [other]
    return any(rows(actual, choice) == reference for choice in choices)


def align_presentation(expected, actual, question):
    """仅处理可验证的展示差异，不删除未知列或改变行顺序。"""
    if not expected or not actual:
        return actual, []
    normalized = [row.copy() for row in actual]
    notes = []
    first = expected[0]
    columns = set(actual[0])
    rank_keys = [
        k for k in columns if re.fullmatch(r"排名|名次|rank|ranking|序号", k, re.I)
    ]
    if len(columns) == len(first) + 1 and len(rank_keys) == 1 and "排名" in question:
        key = rank_keys[0]
        if all(row[key] == i for i, row in enumerate(actual, 1)):
            for row in normalized:
                del row[key]
            notes.append("verified_rank")
    if "分布" in question and len(first) == 2 and len(columns) == 3 and normalized:
        shares = [k for k in columns if re.fullmatch(r"占比|比例|share|ratio", k, re.I)]
        if len(shares) == 1 and all(len(row) == 3 for row in normalized):
            share = shares[0]
            counts = [
                key
                for key in columns
                if key != share
                and all(
                    isinstance(row[key], (int, float, Decimal)) for row in normalized
                )
            ]
            if len(counts) == 1:
                total = sum(float(row[counts[0]]) for row in normalized)
                if total > 0 and all(
                    isinstance(row[share], (int, float, Decimal))
                    and abs(float(row[share]) - float(row[counts[0]]) / total)
                    <= 0.000051
                    for row in normalized
                ):
                    for row in normalized:
                        del row[share]
                    notes.append("verified_share")
    if "year_quarter" in first:
        year = next((k for k in columns if k.lower() in {"year", "年份", "年"}), None)
        quarter = next((k for k in columns if k.lower() in {"quarter", "季度"}), None)
        if (
            year
            and quarter
            and len(columns) == len(first) + 1
            and "year_quarter" not in columns
        ):
            for row in normalized:
                row["year_quarter"] = f"{row.pop(year)}{row.pop(quarter)}"
            notes.append("year_quarter")
    years = set(re.findall(r"20\d{2}", question))
    if "month" in first and len(years) == 1:
        year = next(iter(years))
        for key in columns & normalized[0].keys():
            if not re.fullmatch(
                r"month|year_month|(?:退款|销售)?月份?|年月", key, re.I
            ):
                continue
            matches = [
                re.fullmatch(year + r"[-/]?(0[1-9]|1[0-2])", str(row[key]))
                for row in normalized
            ]
            if all(matches):
                for row, match in zip(normalized, matches, strict=True):
                    row[key] = int(match.group(1))
                notes.append("year_month")
    return normalized, notes


def compare_results(expected: list[dict], actual: list[dict]) -> dict:
    """对比期望结果与实际结果，返回差异详情"""
    expected_bag = _bag(expected)
    actual_bag = _bag(actual)
    missing = list((expected_bag - actual_bag).elements())
    extra = list((actual_bag - expected_bag).elements())
    matched = not missing and not extra and consistent_columns(expected, actual)
    return {
        "bag_match": matched,
        "ordered_match": matched and consistent_columns(expected, actual, ordered=True),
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


def summarize_performance(results):
    times = sorted(r["elapsed_ms"] for r in results)
    return {
        "p50_ms": median(times) if times else None,
        "p95_ms": times[ceil(len(times) * 0.95) - 1] if times else None,
        "llm_calls": sum(r.get("llm_calls", 0) for r in results),
        "reported_tokens": sum(r.get("reported_tokens", 0) for r in results),
        "calls_with_usage": sum(r.get("calls_with_usage", 0) for r in results),
    }


async def run_one_case(
    case: dict, service_factory, semaphore: asyncio.Semaphore
) -> dict:
    """执行单个评测用例：走完整问数链路并对比结果"""
    async with semaphore:
        result = {
            "id": case["id"],
            "question": case["question"],
            "tags": case["tags"],
            "status": "error",
            "order_sensitive": case["order_sensitive"],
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
        usage = ModelUsage()
        events: list[dict] = []
        try:
            service, dw_repository, close_sessions = await service_factory()
            try:
                # 每个用例独立 thread_id，保证互不串记忆
                events, final_state = await service.ask(
                    case["question"], thread_id=f"eval-{case['id']}", callbacks=[usage]
                )

                agent_sql = final_state.get("sql")
                actual_rows = final_state.get("query_result") or []

                result.update(
                    agent_sql=agent_sql,
                    corrections=final_state.get("correct_count", 0),
                    degraded_steps=[
                        e.get("step") for e in events if e.get("status") == "degraded"
                    ],
                    tables=[t["name"] for t in final_state.get("table_infos", [])],
                    metrics=[m["name"] for m in final_state.get("metric_infos", [])],
                )
                if (
                    agent_sql
                    and not any(e.get("type") == "error" for e in events)
                    and any(e.get("type") == "result" for e in events)
                ):
                    # 期望结果由期望 SQL 现场执行得出，保证与 fixtures 数据永远一致
                    expected_rows = await dw_repository.run(case["expected_sql"])
                    actual_rows, presentation = align_presentation(
                        expected_rows, actual_rows, case["question"]
                    )
                    result["presentation"] = presentation
                    comparison = compare_results(expected_rows, actual_rows)
                    if not comparison["bag_match"]:
                        result["reason"] = "结果值或列对应关系不一致"
                    elif case["order_sensitive"] and not comparison["ordered_match"]:
                        result["reason"] = "结果顺序不一致"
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
                            "status": "pass"
                            if comparison["bag_match"]
                            and (
                                not case["order_sensitive"]
                                or comparison["ordered_match"]
                            )
                            else "fail",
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
        result.update(
            llm_calls=usage.calls,
            reported_tokens=usage.tokens,
            calls_with_usage=usage.reported,
        )
        result["elapsed_ms"] = int((time.monotonic() - start) * 1000)
        return result


async def replay(cases, source, out):
    """用当前数仓与评分规则复核已有 SQL，保留原始在线报告。"""
    report = json.loads(source.read_text(encoding="utf8"))
    by_id = {item["id"]: item for item in report["results"]}
    records = []
    dw_mysql_client_manager.init()
    try:
        async with dw_mysql_client_manager.session_factory() as session:
            repo = DWMySQLRepository(session)
            for case in cases:
                item = by_id.get(case["id"])
                if not item:
                    continue
                record = {
                    "id": case["id"],
                    "previous": item["status"],
                    "status": "error",
                }
                records.append(record)
                if (
                    item["status"] == "error"
                    or not item.get("agent_sql")
                    or item["question"] != case["question"]
                ):
                    continue
                try:
                    await repo.validate(item["agent_sql"])
                    actual = await repo.run(item["agent_sql"])
                    expected = await repo.run(case["expected_sql"])
                    actual, notes = align_presentation(
                        expected, actual, case["question"]
                    )
                    diff = compare_results(expected, actual)
                    ok = diff[
                        "ordered_match" if case["order_sensitive"] else "bag_match"
                    ]
                    record.update(
                        status="pass" if ok else "fail", presentation=notes, diff=diff
                    )
                except Exception as exc:
                    record["reason"] = type(exc).__name__
    finally:
        await dw_mysql_client_manager.close()
    if not records:
        raise ValueError("报告中没有可复核的匹配用例")
    passed = sum(rec["status"] == "pass" for rec in records)
    out.mkdir(exist_ok=True, parents=True)
    path = out / f"replay_{source.stem}_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(
        json.dumps(
            {
                "source": source.name,
                "total": len(records),
                "passed": passed,
                "results": records,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf8",
    )
    print(f"只读复核 {passed}/{len(records)}，报告 {path}")
    return int(passed != len(records))


async def main() -> int:
    parser = argparse.ArgumentParser(description="NL2SQL 评测回归运行器")
    parser.add_argument("-c", "--cases", default=str(DEFAULT_CASES))
    parser.add_argument(
        "--replay-report", help="仅对本地报告中的成功执行 SQL 做只读复核，不调用模型"
    )
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 条（冒烟）")
    parser.add_argument(
        "--tags", default=None, help="逗号分隔的标签过滤，如：退款,渠道"
    )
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

    if not cases or args.concurrency < 1:
        parser.error("需要至少一个用例，并发数必须大于零")
    if args.replay_report:
        return await replay(cases, Path(args.replay_report), Path(args.report_dir))
    # 独立单轮评测不读写线上用户记忆。
    evaluation_graph = graph_builder.compile(checkpointer=False)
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
            graph=evaluation_graph,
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
        print(
            f"[{done}/{len(cases)}] {marker} {result['id']} ({result['elapsed_ms']}ms)"
        )

    # 汇总统计
    passed = [r for r in results if r["status"] == "pass"]
    failed = [r for r in results if r["status"] == "fail"]
    errored = [r for r in results if r["status"] == "error"]
    sql_match_count = sum(1 for r in results if r["sql_match"])
    ordered_match_count = sum(1 for r in results if r["ordered_match"] is True)
    order_sensitive_count = sum(1 for r in results if r["order_sensitive"])

    print("\n===== 评测汇总 =====")
    print(
        f"总数 {len(results)} | 通过 {len(passed)} | 失败 {len(failed)} | 错误 {len(errored)}"
    )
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
                print(
                    f"  期望 SQL  : {[c for c in cases if c['id'] == r['id']][0]['expected_sql']}"
                )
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
        "model": app_config.llm.model_name,
        "fast_model": app_config.llm.fast_model or app_config.llm.model_name,
        "performance": summarize_performance(results),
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
    print(report["performance"])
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
