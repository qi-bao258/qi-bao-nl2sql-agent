"""
SQL 安全校验闸门

在执行模型生成的 SQL 之前做静态白名单校验，防止提示词注入诱导出
写操作、多语句执行、注释绕过或危险函数调用。
校验失败抛出 SQLGuardError，错误信息可直接写入 state["error"]
进入 correct_sql 修正循环，或由调用方拒绝执行。
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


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

# 注释可能被用来绕过拼接到 explain 的校验，直接拒绝（宁可误杀不可放过）
_COMMENT_MARKERS = ("--", "/*", "#")

# 允许的顶层语句类型：纯查询或多个查询的 UNION，其余全部拒绝
_ALLOWED_ROOT_TYPES = (exp.Select, exp.Union)


def guard_select_sql(sql: str) -> None:
    """校验一条 SQL 是否为安全的只读查询，不通过则抛出 SQLGuardError"""

    text = sql.strip() if sql else ""
    if not text:
        raise SQLGuardError("SQL 为空，无法执行")

    # 1. 注释检测：字符串字面量中含 -- 或 # 会被误杀，属于安全优先的取舍
    for marker in _COMMENT_MARKERS:
        if marker in text:
            raise SQLGuardError(f"SQL 中不允许包含注释（检测到 {marker}）")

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
