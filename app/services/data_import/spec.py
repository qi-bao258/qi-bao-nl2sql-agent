"""
导入目标表规格抽象（横向扩展的唯一改造点）

新增一张目标表的标准动作：
1. 仿照 order_spec.py 写一个 TableImportSpec 子类（或直接构造实例）
2. 在 registry.py 注册 target key
路由、解析、映射、校验、事务、日志全部复用，无需改动其他模块。
"""

import re
from dataclasses import dataclass
from typing import Callable

from app.services.data_import.errors import ImportIssue
from app.services.data_import.parser import ParsedFile

# 数值里的千分位分隔符（业务导出常见 1,234.56）
_THOUSANDS_RE = re.compile(r",")
# YYYYMMDD 形式的整数日期
_DATE_RE = re.compile(r"^\d{8}$")


def _normalize_header(header: str) -> str:
    """表头归一化：小写、去空格与下划线（「Order ID」与「order_id」等价）"""

    return header.strip().lower().replace(" ", "").replace("_", "")


@dataclass(frozen=True)
class ColumnSpec:
    """单个目标列的规格：类型、必填、长度约束、别名与行级校验器"""

    name: str
    label: str
    ctype: type  # str / int / float
    required: bool = True
    max_len: int | None = None
    # 业务导出中常见的表头别名（匹配时统一小写、去空白比较）
    aliases: tuple[str, ...] = ()
    # 行级校验器：(字段名, 转换后的值) -> 错误消息 或 None
    validators: tuple[Callable[[str, object], str | None], ...] = ()

    def match_header(self, header: str) -> bool:
        """表头是否映射到本列：标准英文名、中文 label 或任一别名命中即算

        归一化规则：小写、去空格与下划线，因此「Order ID」「order_id」「ORDERID」等价。
        """

        normalized = _normalize_header(header)
        if normalized == _normalize_header(self.name):
            return True
        if normalized == _normalize_header(self.label):
            return True
        return normalized in (_normalize_header(alias) for alias in self.aliases)


@dataclass(frozen=True)
class FkCheck:
    """外键一致性检查声明：目标列的取值必须存在于维度表对应列"""

    column: str
    dim_table: str
    dim_column: str
    # 错误消息里对该维度表的称呼（如「商品维度 dim_product」）
    label: str


class TableImportSpec:
    """一张目标表的完整导入规格"""

    def __init__(
        self,
        key: str,
        display_name: str,
        target_table: str,
        columns: list[ColumnSpec],
        pk_column: str,
        fk_checks: list[FkCheck] | None = None,
        insert_hint: str = "",
    ):
        self.key = key
        self.display_name = display_name
        self.target_table = target_table
        self.columns = columns
        self.pk_column = pk_column
        self.fk_checks = fk_checks or []
        # 字段顺序说明（前端展示映射结果用）
        self.insert_hint = insert_hint

    # ---------- 表头映射 ----------

    def map_headers(self, headers: list[str]) -> tuple[dict[str, int], list[str], list[ImportIssue]]:
        """表头 -> 目标列的映射

        返回 (列名 -> 表头下标, 被忽略的表头, 问题列表)。
        必填列缺失 / 一个表头命中多列 / 一列命中多个表头 都视为映射失败（严格策略）。
        """

        issues: list[ImportIssue] = []
        mapping: dict[str, int] = {}
        # 表头下标 -> 命中的目标列（用于发现一个表头被两个列同时匹配的反常情况）
        used: dict[int, list[str]] = {}

        for column in self.columns:
            hits = [index for index, header in enumerate(headers) if column.match_header(header)]
            if len(hits) > 1:
                issues.append(
                    ImportIssue(
                        message=(
                            f"表头「{headers[hits[0]]}」与「{headers[hits[1]]}」都映射到字段 "
                            f"{column.name}（{column.label}），请只保留一个"
                        )
                    )
                )
                continue
            if not hits:
                if column.required:
                    issues.append(
                        ImportIssue(
                            message=(
                                f"缺少必填字段 {column.name}（{column.label}）："
                                f"文件表头中没有找到「{column.name}」或其常见别名"
                            )
                        )
                    )
                continue
            mapping[column.name] = hits[0]
            used.setdefault(hits[0], []).append(column.name)

        ignored: list[str] = []
        for index, header in enumerate(headers):
            if index not in used:
                ignored.append(header)

        return mapping, ignored, issues

    # ---------- 行级转换与校验 ----------

    def coerce_row(
        self, row_number: int, mapping: dict[str, int], row: list[str]
    ) -> tuple[dict[str, object], list[ImportIssue]]:
        """把一行原始字符串转换为带类型的字段字典，并做行级校验

        所有字段问题一次性收集（不 fail-fast），让用户一轮改完所有错误。
        """

        values: dict[str, object] = {}
        issues: list[ImportIssue] = []

        for column in self.columns:
            if column.name not in mapping:
                # 非必填且文件里没有该列：跳过（由 map_headers 保证必填列已在映射里）
                continue
            raw = row[mapping[column.name]].strip()
            raw_display = raw if len(raw) <= 50 else raw[:50] + "…"

            if raw == "":
                if column.required:
                    issues.append(
                        ImportIssue(
                            message=f"{column.label}（{column.name}）为必填项，不能为空",
                            row=row_number,
                            field=column.name,
                            value=raw_display,
                        )
                    )
                else:
                    values[column.name] = None
                continue

            converted: object
            if column.ctype is str:
                if column.max_len is not None and len(raw) > column.max_len:
                    issues.append(
                        ImportIssue(
                            message=f"{column.label}（{column.name}）长度超过上限 {column.max_len} 字符",
                            row=row_number,
                            field=column.name,
                            value=raw_display,
                        )
                    )
                    continue
                converted = raw
            elif column.ctype is int:
                error, converted = _coerce_int(raw)
                if error:
                    issues.append(
                        ImportIssue(
                            message=f"{column.label}（{column.name}）必须是整数，当前值无法解析",
                            row=row_number,
                            field=column.name,
                            value=raw_display,
                        )
                    )
                    continue
            elif column.ctype is float:
                error, converted = _coerce_float(raw)
                if error:
                    issues.append(
                        ImportIssue(
                            message=f"{column.label}（{column.name}）必须是数字，当前值无法解析",
                            row=row_number,
                            field=column.name,
                            value=raw_display,
                        )
                    )
                    continue
            else:  # pragma: no cover - 规格写错类型时的防御
                raise ValueError(f"列 {column.name} 配置了不支持的类型 {column.ctype}")

            for validator in column.validators:
                message = validator(column.name, converted)
                if message:
                    issues.append(
                        ImportIssue(
                            message=message,
                            row=row_number,
                            field=column.name,
                            value=raw_display,
                        )
                    )

            values[column.name] = converted

        return values, issues

    # ---------- 汇总 ----------

    def validate_file(self, parsed: ParsedFile) -> tuple[dict[int, dict[str, object]], list[ImportIssue], list[str], list[ImportIssue]]:
        """对整个文件做表头映射 + 全量行级校验

        返回 (行号 -> 字段字典, 映射问题, 被忽略表头, 校验问题)。
        只要任一问题非空，调用方即整批拒绝。
        """

        mapping, ignored, mapping_issues = self.map_headers(parsed.headers)
        if mapping_issues:
            return {}, mapping_issues, ignored, []

        row_values: dict[int, dict[str, object]] = {}
        row_issues: list[ImportIssue] = []
        for row_number, row in zip(parsed.data_row_numbers, parsed.rows):
            values, issues = self.coerce_row(row_number, mapping, row)
            row_values[row_number] = values
            row_issues.extend(issues)

        return row_values, mapping_issues, ignored, row_issues

    def insert_sql(self, columns: list[str]) -> str:
        """生成 INSERT 语句：列名来自规格白名单与实际映射交集，无任何外部输入拼接"""

        allowed = [column.name for column in self.columns]
        used = [name for name in columns if name in allowed]
        placeholders = ", ".join(f":{name}" for name in used)
        column_list = ", ".join(used)
        return f"INSERT INTO {self.target_table} ({column_list}) VALUES ({placeholders})"


# ---------- 类型转换工具 ----------


def _coerce_int(raw: str) -> tuple[str | None, int | None]:
    """转整数：容忍千分位与 '8.0' 形式；失败返回 (错误, None)"""

    cleaned = _THOUSANDS_RE.sub("", raw).strip()
    try:
        return None, int(cleaned)
    except ValueError:
        try:
            as_float = float(cleaned)
        except ValueError:
            return "not_int", None
        if as_float.is_integer():
            return None, int(as_float)
        return "not_int", None


def _coerce_float(raw: str) -> tuple[str | None, float | None]:
    """转浮点：容忍千分位；失败返回 (错误, None)"""

    cleaned = _THOUSANDS_RE.sub("", raw).strip()
    try:
        return None, float(cleaned)
    except ValueError:
        return "not_float", None


# ---------- 常用校验器（spec 文件按需取用） ----------


def positive_int_validator(field_name: str, value: object) -> str | None:
    """整数必须 > 0"""

    if isinstance(value, int) and value <= 0:
        return f"{field_name} 必须为正整数"
    return None


def non_negative_float_validator(field_name: str, value: object) -> str | None:
    """浮点必须 >= 0"""

    if isinstance(value, (int, float)) and value < 0:
        return f"{field_name} 不能为负数"
    return None


def make_date_id_validator(label: str = "日期"):
    """校验 YYYYMMDD 整数是真实存在的日历日期"""

    import datetime as _dt

    def validator(field_name: str, value: object) -> str | None:
        text = str(value)
        if not _DATE_RE.match(text):
            return f"{label}必须是 YYYYMMDD 形式的 8 位日期"
        try:
            _dt.date(int(text[:4]), int(text[4:6]), int(text[6:]))
        except ValueError:
            return f"{label}不是真实存在的日期（如 20250230）"
        return None

    return validator
