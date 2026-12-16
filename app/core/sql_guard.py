"""
SQL 安全校验闸门

在执行模型生成的 SQL 之前做静态白名单校验，防止提示词注入诱导出
写操作、多语句执行、注释绕过或危险函数调用。
校验失败抛出 SQLGuardError，错误信息可直接写入 state["error"]
进入 correct_sql 修正循环，或由调用方拒绝执行。
"""

from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError


class SQLGuardError(ValueError):
    """SQL 未通过安全校验时抛出，message 面向修正链路可读"""


# MySQL 中这些函数会造成阻塞或文件/系统访问，一律拒绝
_DANGEROUS_FUNCTIONS = {
    "sleep",
    "benchmark",
    "load_file",
    "get_lock",
    "release_lock",
    "sys_eval",
    "sys_exec",
    "exec",
}

# 允许的顶层语句类型：纯查询或多个查询的 UNION，其余全部拒绝
_ALLOWED_ROOT_TYPES = (exp.Select, exp.Union)


def guard_select_sql(sql: str) -> None:
    """校验一条 SQL 是否为安全的只读查询，不通过则抛出 SQLGuardError"""

    text = sql.strip() if sql else ""
    if not text:
        raise SQLGuardError("SQL 为空，无法执行")

    # 1. 注释检测（词法级）：只拦截真正的 SQL 注释，避免误杀字符串字面量里的 # 或 --
    try:
        tokens = sqlglot.tokenize(text, read="mysql")
    except TokenError as e:
        raise SQLGuardError(f"SQL 词法无法解析，可能包含非法字符：{e}") from e

    if any(token.comments for token in tokens):
        raise SQLGuardError("SQL 中不允许包含注释")

    # 2. 多语句检测：parse 返回多棵语法树说明存在分号拼接的多条语句
    # 解析失败的 SQL（如 INTO OUTFILE 或语法混乱）统一收敛为 SQLGuardError，
    # 避免裸 ParseError 逃逸到节点层破坏统一的错误处理链路
    try:
        statements = [s for s in sqlglot.parse(text, read="mysql") if s is not None]
    except ParseError as e:
        raise SQLGuardError(f"SQL 无法解析，可能包含非法语法：{e}") from e
    if len(statements) != 1:
        raise SQLGuardError("只允许执行单条 SQL 语句，禁止分号拼接多条语句")

    root = statements[0]

    # 3. 语句类型白名单：只放行 SELECT / UNION，杜绝 INSERT UPDATE DELETE DDL
    if not isinstance(root, _ALLOWED_ROOT_TYPES):
        raise SQLGuardError(
            f"只允许 SELECT 查询语句，当前语句类型为 {root.key.upper()}"
        )

    # 4. SELECT INTO outfile/dumpfile 会把查询结果写进服务器文件，必须拒绝
    if root.args.get("into"):
        raise SQLGuardError("禁止 SELECT INTO 导出文件操作")

    # 5. 危险函数黑名单：遍历全部节点，拦截 Anonymous 函数调用
    for node in root.walk():
        if isinstance(node, exp.Anonymous):
            name = (node.name or "").lower()
            if name in _DANGEROUS_FUNCTIONS:
                raise SQLGuardError(f"禁止调用危险函数 {name.upper()}")


def check_explain_plan(
    explain_rows: list[dict[str, Any]], max_scan_rows: int = 500000
) -> None:
    """校验 MySQL EXPLAIN 执行计划，拦截高成本全表扫描或超大扫描行数的慢查询"""

    if max_scan_rows <= 0 or not explain_rows:
        return

    for row in explain_rows:
        scan_type = str(row.get("type") or "").upper()
        est_rows_raw = row.get("rows")
        try:
            est_rows = int(est_rows_raw) if est_rows_raw is not None else 0
        except (TypeError, ValueError):
            est_rows = 0

        table_name = row.get("table") or "unknown"
        if scan_type == "ALL" and est_rows > max_scan_rows:
            raise SQLGuardError(
                f"查询对表 {table_name} 触发了大规模全表扫描（预估 {est_rows} 行，"
                f"上限 {max_scan_rows} 行），请缩小时间范围或补充索引过滤条件"
            )
        if est_rows > max_scan_rows * 2:
            raise SQLGuardError(
                f"查询对表 {table_name} 预估扫描行数过大（{est_rows} 行），"
                "可能存在缺少关联条件或笛卡尔积风险，请优化查询条件"
            )


def _build_rls_predicate(qualifier: str, column: str, value: Any) -> exp.Expression:
    """构造单条行级权限过滤条件：<qualifier>.<column> = <val> 或 IN (...)"""

    col_expr = exp.Column(
        this=exp.to_identifier(column),
        table=exp.to_identifier(qualifier),
    )
    if isinstance(value, (list, tuple, set)):
        literals = [exp.convert(v) for v in value]
        if not literals:
            # 空集合权限代表无权查看任何行，注入恒假条件 1 = 0
            return exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(0))
        return exp.In(this=col_expr, expressions=literals)
    if value is None:
        return exp.Is(this=col_expr, expression=exp.Null())
    return exp.EQ(this=col_expr, expression=exp.convert(value))


def apply_row_level_security(
    sql: str, table_filters: dict[str, dict[str, Any]]
) -> str:
    """基于 sqlglot AST 为 SQL 中出现的受控表自动注入行级权限（RLS）WHERE 条件

    Args:
        sql: 已通过 guard_select_sql 校验的只读 SQL
        table_filters: 表名 -> {列名: 允许值或值列表}，如 {"fact_order": {"region_id": [1, 2]}}

    Returns:
        注入行级过滤条件后的 MySQL 方言 SQL
    """

    if not table_filters:
        return sql

    guard_select_sql(sql)
    normalized_filters = {k.lower(): v for k, v in table_filters.items() if v}
    if not normalized_filters:
        return sql

    tree = sqlglot.parse_one(sql, read="mysql")

    for select_node in tree.find_all(exp.Select):
        predicates: list[exp.Expression] = []

        # 收集当前 SELECT 作用域直接引用的 FROM 与 JOIN 表（不穿透到下层子查询，避免重复）
        direct_tables: list[exp.Table] = []
        from_clause = select_node.args.get("from_")
        if from_clause and isinstance(from_clause.this, exp.Table):
            direct_tables.append(from_clause.this)
        for join in select_node.args.get("joins") or []:
            if isinstance(join.this, exp.Table):
                direct_tables.append(join.this)

        for table_node in direct_tables:
            table_name = (table_node.name or "").lower()
            col_filters = normalized_filters.get(table_name)
            if not col_filters:
                continue
            qualifier = table_node.alias or table_node.name
            for col_name, allowed_val in col_filters.items():
                predicates.append(_build_rls_predicate(qualifier, col_name, allowed_val))

        if predicates:
            combined = predicates[0]
            for pred in predicates[1:]:
                combined = exp.and_(combined, pred)
            select_node.where(combined, append=True, copy=False)

    return tree.sql(dialect="mysql")


if __name__ == "__main__":
    # 本地快速自测：合法通过，非法各抛 SQLGuardError
    guard_select_sql("select region, sum(amount) from fact_order group by region")
    for bad in [
        "delete from fact_order",
        "select 1; drop table fact_order",
        "select sleep(10)",
        "select * from fact_order into outfile '/tmp/x'",
        "select 1 -- comment",
        "update fact_order set amount = 0",
    ]:
        try:
            guard_select_sql(bad)
        except SQLGuardError:
            continue
        raise SystemExit(f"危险 SQL 未被拦截: {bad}")
    print("sql_guard 自测通过")
