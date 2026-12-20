"""
数据导入服务编排：解析 -> 映射 -> 行级校验 -> 一致性检查 -> 事务导入 -> 导入日志

事务边界与严格全有或全无策略：
- 所有解析、映射、行级校验在打开事务之前完成，任何失败直接拒绝，不触碰数据库；
- 一致性检查（库内主键冲突、维度外键缺失）与 INSERT 在同一个事务里执行，
  INSERT 成功才提交，任何一步异常整体回滚；
- 导入日志（import_log）在独立连接/事务中写入，成功与被拒绝的批次都留痕，
  日志写失败只记警告，不影响导入结果本身。

一致性检查错误按「冲突值 -> 受影响行号」分组报告，避免大文件刷屏。
"""

import hashlib
import os
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from app.clients.mysql_client_manager import dw_write_mysql_client_manager
from app.core.audit import audit_logger
from app.core.log import logger
from app.services.data_import.errors import ImportIssue, ImportOutcome
from app.services.data_import.parser import FileParseError, parse_upload
from app.services.data_import.registry import get_spec
from app.services.data_import.spec import TableImportSpec

# 上传文件大小上限（典型几百行 CSV 远小于此值，用于挡误传）
MAX_FILE_BYTES = (2 if os.getenv("SHOPKEEPER_MODE")=="lite" else 10) * 1024 * 1024
# 响应中最多返回的错误条数（全部错误已写入导入日志摘要）
MAX_ISSUES_IN_RESPONSE = 100
# IN 查询分块大小
_CHUNK_SIZE = 500
# 主键冲突时最多列出多少个冲突值（超出部分提示查看日志）
_MAX_PK_EXAMPLES = 10


def _chunked(items: list, size: int = _CHUNK_SIZE):
    """把列表切成 IN 查询用的小块"""

    for start in range(0, len(items), size):
        yield items[start : start + size]


class DataImportService:
    """导入流水线编排器（无状态，进程级单例）"""

    async def import_file(
        self, target: str, file_name: str, data: bytes, operator: str
    ) -> ImportOutcome:
        """执行一次完整导入；任何失败都会在 outcome.success=False 中体现

        本方法不抛业务异常：文件解析失败、校验失败、一致性检查失败都归入
        outcome.issues；只有基础设施级故障（数据库连不上等）才向上抛。
        """

        started = time.monotonic()
        batch_id = str(uuid.uuid4())
        spec = get_spec(target)
        if spec is None:
            raise KeyError(f"未注册的导入目标：{target}")

        if len(data) > MAX_FILE_BYTES:
            outcome = ImportOutcome(
                target=target, file_name=file_name, batch_id=batch_id,
                issues=[ImportIssue(message=f"文件超过 {MAX_FILE_BYTES // 1024 // 1024}MB 上限")],
            )
            await self._write_import_log(outcome, data, operator)
            return outcome

        outcome = ImportOutcome(target=target, file_name=file_name, batch_id=batch_id)

        try:
            parsed = parse_upload(file_name, data)
        except FileParseError as exc:
            outcome.issues.append(ImportIssue(message=str(exc)))
            await self._write_import_log(outcome, data, operator)
            return outcome

        outcome.total_rows = len(parsed.rows)

        # ---------- 阶段 1~2：表头映射 + 全量行级校验（不开事务，不碰库） ----------
        row_values, mapping_issues, ignored, row_issues = spec.validate_file(parsed)
        outcome.ignored_headers = ignored
        outcome.issues.extend(mapping_issues)
        outcome.issues.extend(row_issues)
        if outcome.issues:
            await self._write_import_log(outcome, data, operator)
            self._audit(outcome, operator)
            return outcome

        if not row_values:
            outcome.issues.append(ImportIssue(message="文件没有任何数据行"))
            await self._write_import_log(outcome, data, operator)
            return outcome

        # ---------- 阶段 3：一致性检查 + 事务导入 ----------
        issues = await self._check_and_insert(spec, row_values, outcome)
        outcome.issues.extend(issues)

        outcome.duration_ms = int((time.monotonic() - started) * 1000)
        await self._write_import_log(outcome, data, operator)
        self._audit(outcome, operator)
        return outcome

    # ---------- 一致性检查与事务写入 ----------

    async def _check_and_insert(
        self,
        spec: TableImportSpec,
        row_values: dict[int, dict[str, object]],
        outcome: ImportOutcome,
    ) -> list[ImportIssue]:
        """库内检查 + 插入；全部包在一个事务里，插入失败整体回滚

        检查发现问题时不执行 INSERT（事务内只读后直接返回），调用方按拒绝处理。
        """

        issues: list[ImportIssue] = []
        # 按文件行号顺序取出待插入数据
        ordered_rows = [row_values[row_number] for row_number in sorted(row_values)]

        pk_values = [row[spec.pk_column] for row in ordered_rows]

        async with dw_write_mysql_client_manager.session_factory() as session:
            async with session.begin():
                # 3a. 库内主键冲突检查（严格策略：已存在即整批拒绝）
                existing = await self._select_existing_keys(
                    session, spec.target_table, spec.pk_column, pk_values
                )
                if existing:
                    outcome.success = False
                    issues.extend(self._pk_conflict_issues(existing, pk_values, spec))
                    return issues

                # 3b. 维度外键一致性检查
                fk_issues = await self._check_foreign_keys(session, spec, ordered_rows)
                if fk_issues:
                    issues.extend(fk_issues)
                    return issues

                # 3c. 逐行插入；executemany 形式，任一行失败整体回滚
                insert_sql = spec.insert_sql(list(ordered_rows[0].keys()))
                await session.execute(text(insert_sql), ordered_rows)

        outcome.success = True
        outcome.inserted_rows = len(ordered_rows)
        return issues

    async def _select_existing_keys(
        self, session, table: str, pk_column: str, pk_values: list[object]
    ) -> list[object]:
        """查询目标表中已存在的业务主键（表/列名来自规格白名单，无注入面）"""

        unique_values = list({str(value) for value in pk_values})
        existing: list[object] = []
        for chunk in _chunked(unique_values):
            placeholders = ", ".join(f":pk_{i}" for i in range(len(chunk)))
            params = {f"pk_{i}": value for i, value in enumerate(chunk)}
            result = await session.execute(
                text(f"SELECT {pk_column} FROM {table} WHERE {pk_column} IN ({placeholders})"),
                params,
            )
            existing.extend(row[0] for row in result)
        return existing

    def _pk_conflict_issues(
        self, existing: list[object], pk_values: list[object], spec: TableImportSpec
    ) -> list[ImportIssue]:
        """主键冲突按冲突值分组：每个已存在的主键一条，附首次出现的行号"""

        issues: list[ImportIssue] = []
        # 行号顺序与 pk_values 顺序一致（都来自 ordered_rows）
        first_row_by_value: dict[str, int] = {}
        for offset, value in enumerate(pk_values):
            key = str(value)
            if key not in first_row_by_value:
                first_row_by_value[key] = 2 + offset

        for value in existing[:_MAX_PK_EXAMPLES]:
            key = str(value)
            issues.append(
                ImportIssue(
                    message=(
                        f"{spec.pk_column}={key} 在数仓中已存在"
                        f"（首次出现于第 {first_row_by_value.get(key, '?')} 行）；"
                        "严格策略下整批拒绝，请剔除重复记录后重新导入"
                    ),
                    field=spec.pk_column,
                    value=key,
                )
            )
        if len(existing) > _MAX_PK_EXAMPLES:
            issues.append(
                ImportIssue(
                    message=f"另有 {len(existing) - _MAX_PK_EXAMPLES} 个已存在主键未逐一列出",
                    field=spec.pk_column,
                )
            )
        return issues

    async def _check_foreign_keys(
        self, session, spec: TableImportSpec, ordered_rows: list[dict[str, object]]
    ) -> list[ImportIssue]:
        """维度外键检查：目标列每个取值都必须存在于对应维度表

        按缺失值分组报告，每个缺失值一条问题并附受影响行号（最多列 5 个行号示例）。
        """

        issues: list[ImportIssue] = []
        for check in spec.fk_checks:
            value_rows: dict[str, list[int]] = {}
            for offset, row in enumerate(ordered_rows):
                value = row.get(check.column)
                if value is None:
                    continue
                value_rows.setdefault(str(value), []).append(2 + offset)

            if not value_rows:
                continue

            present: set[str] = set()
            for chunk in _chunked(list(value_rows)):
                placeholders = ", ".join(f":fk_{i}" for i in range(len(chunk)))
                params = {f"fk_{i}": value for i, value in enumerate(chunk)}
                result = await session.execute(
                    text(
                        f"SELECT {check.dim_column} FROM {check.dim_table} "
                        f"WHERE {check.dim_column} IN ({placeholders})"
                    ),
                    params,
                )
                present.update(str(row[0]) for row in result)

            for missing in sorted(set(value_rows) - present):
                affected = value_rows[missing]
                row_examples = ", ".join(str(n) for n in affected[:5])
                more = f" 等 {len(affected)} 行" if len(affected) > 5 else ""
                issues.append(
                    ImportIssue(
                        message=(
                            f"{check.column}={missing} 在 {check.label} 中不存在"
                            f"（影响第 {row_examples}{more} 行）；"
                            "请先补齐维度数据或修正取值"
                        ),
                        field=check.column,
                        value=missing,
                    )
                )
        return issues

    # ---------- 导入日志与审计 ----------

    async def _write_import_log(
        self, outcome: ImportOutcome, data: bytes, operator: str
    ) -> None:
        """写导入日志；独立事务，失败只警告不影响导入结果"""

        file_hash = hashlib.sha256(data).hexdigest()
        try:
            async with dw_write_mysql_client_manager.session_factory() as session:
                async with session.begin():
                    await session.execute(
                        text(
                            "INSERT INTO import_log (batch_id, target_table, file_name, "
                            "file_hash, total_rows, inserted_rows, success, error_count, "
                            "error_summary, operator, duration_ms) "
                            "VALUES (:batch_id, :target_table, :file_name, :file_hash, "
                            ":total_rows, :inserted_rows, :success, :error_count, "
                            ":error_summary, :operator, :duration_ms)"
                        ),
                        {
                            "batch_id": outcome.batch_id,
                            "target_table": outcome.target,
                            "file_name": outcome.file_name[:255],
                            "file_hash": file_hash,
                            "total_rows": outcome.total_rows,
                            "inserted_rows": outcome.inserted_rows,
                            "success": 1 if outcome.success else 0,
                            "error_count": outcome.error_count,
                            "error_summary": outcome.summary()[:2000],
                            "operator": operator,
                            "duration_ms": outcome.duration_ms,
                        },
                    )
        except Exception as exc:  # noqa: BLE001 - 日志失败不阻断业务结果
            logger.warning(f"导入日志写入失败（batch_id={outcome.batch_id}）：{exc}")

    def _audit(self, outcome: ImportOutcome, operator: str) -> None:
        """审计日志：导入属高危写操作，成败都留痕"""

        status = "成功" if outcome.success else "拒绝"
        audit_logger.info(
            f"数据导入{status}：operator={operator} target={outcome.target} "
            f"file={outcome.file_name} batch={outcome.batch_id} "
            f"total_rows={outcome.total_rows} inserted={outcome.inserted_rows} "
            f"errors={outcome.error_count} duration_ms={outcome.duration_ms}"
        )

    async def list_logs(self, limit: int = 20) -> list[dict]:
        """最近导入日志（admin 查询用）"""

        limit = max(1, min(limit, 100))
        async with dw_write_mysql_client_manager.session_factory() as session:
            result = await session.execute(
                text(
                    "SELECT id, batch_id, target_table, file_name, file_hash, total_rows, "
                    "inserted_rows, success, error_count, error_summary, operator, "
                    "duration_ms, created_at FROM import_log ORDER BY id DESC LIMIT :limit"
                ),
                {"limit": limit},
            )
            rows = result.mappings().fetchall()

        logs = []
        for row in rows:
            created_at = row["created_at"]
            if isinstance(created_at, datetime):
                created_at = created_at.astimezone(timezone.utc).isoformat()
            logs.append(
                {
                    "id": int(row["id"]),
                    "batch_id": row["batch_id"],
                    "target_table": row["target_table"],
                    "file_name": row["file_name"],
                    "file_hash": row["file_hash"],
                    "total_rows": int(row["total_rows"]),
                    "inserted_rows": int(row["inserted_rows"]),
                    "success": bool(row["success"]),
                    "error_count": int(row["error_count"]),
                    "error_summary": row["error_summary"],
                    "operator": row["operator"],
                    "duration_ms": int(row["duration_ms"]),
                    "created_at": created_at,
                }
            )
        return logs


# 进程级单例：路由层直接使用
data_import_service = DataImportService()
