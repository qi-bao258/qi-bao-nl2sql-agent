"""
sql_guard 单元测试

只覆盖纯内存的静态校验逻辑，不依赖 MySQL/Qdrant/ES 等基础设施，
可在本地或 CI 中直接运行：uv run pytest tests/ -v
"""

import pytest

from app.core.sql_guard import (
    SQLGuardError,
    apply_row_level_security,
    check_explain_plan,
    guard_select_sql,
)


def test_valid_select_passes():
    """常规聚合查询应该通过"""
    guard_select_sql(
        "select region, sum(amount) as total from fact_order group by region"
    )


def test_valid_select_with_where_order_limit_passes():
    """带条件、排序、分页的查询应该通过"""
    guard_select_sql(
        "select order_id, amount from fact_order "
        "where region = '华北' order by amount desc limit 10"
    )


def test_valid_union_passes():
    """UNION 查询仍然是只读语句，应该通过"""
    guard_select_sql("select region from fact_order union select region from dim_store")


def test_valid_cte_passes():
    """WITH 子查询（CTE）应该通过"""
    guard_select_sql("with t as (select region from fact_order) select count(*) from t")


@pytest.mark.parametrize(
    "sql",
    [
        # 写操作
        "delete from fact_order",
        "update fact_order set amount = 0",
        "insert into fact_order values (1)",
        "drop table fact_order",
        "truncate table fact_order",
        # 多语句
        "select 1; drop table fact_order",
        "select 1; select 2",
        # 危险函数
        "select sleep(10)",
        "select benchmark(1000000, md5('x'))",
        "select load_file('/etc/passwd')",
        # 导出文件
        "select * from fact_order into outfile '/tmp/x'",
        # 注释
        "select 1 -- trailing comment",
        "select /* hint */ 1",
        "select 1 # mysql comment",
        # 空与异常输入
        "",
        "   ",
    ],
)
def test_dangerous_sql_rejected(sql):
    """所有危险形态都必须被拦截"""
    with pytest.raises(SQLGuardError):
        guard_select_sql(sql)


def test_string_literal_with_comment_markers_passes():
    """字符串字面量中包含 # 或 -- 不应被误杀"""
    guard_select_sql(
        "SELECT * FROM dim_product WHERE product_name = 'T恤#黑色' AND brand = 'A--B'"
    )


def test_check_explain_plan_allows_normal_scan():
    """正常索引查询或小表扫描应放行"""
    check_explain_plan([{"table": "fact_order", "type": "ref", "rows": 1200}], 500000)
    check_explain_plan([{"table": "dim_product", "type": "ALL", "rows": 50}], 500000)


def test_check_explain_plan_rejects_large_full_table_scan():
    """大表全表扫描或超大预估行数必须被拦截"""
    with pytest.raises(SQLGuardError, match="全表扫描"):
        check_explain_plan(
            [{"table": "fact_order", "type": "ALL", "rows": 600000}], 500000
        )

    with pytest.raises(SQLGuardError, match="扫描行数过大"):
        check_explain_plan(
            [{"table": "fact_order", "type": "ref", "rows": 1200000}], 500000
        )


def test_apply_row_level_security_single_and_join():
    """行级权限重写应按别名或表名精确注入 WHERE 条件"""
    sql = (
        "SELECT f.order_id, r.region_name FROM fact_order f "
        "JOIN dim_region r ON f.region_id = r.region_id"
    )
    rewritten = apply_row_level_security(
        sql,
        {"fact_order": {"region_id": [1, 2]}, "dim_region": {"region_name": "华东"}},
    )
    assert "f.region_id IN (1, 2)" in rewritten
    assert "r.region_name = '华东'" in rewritten


def test_apply_row_level_security_cte_and_empty_list():
    """CTE 内的受控表同样应被注入，空列表权限应注入 1 = 0 恒假条件"""
    sql = "WITH t AS (SELECT order_id, order_amount FROM fact_order) SELECT * FROM t"
    rewritten = apply_row_level_security(sql, {"fact_order": {"shop_id": []}})
    assert "1 = 0" in rewritten
