"""
sql_guard 单元测试

只覆盖纯内存的静态校验逻辑，不依赖 MySQL/Qdrant/ES 等基础设施，
可在本地或 CI 中直接运行：uv run pytest tests/ -v
"""

import pytest

from app.core.sql_guard import SQLGuardError, guard_select_sql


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
