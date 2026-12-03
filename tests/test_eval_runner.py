"""
NL2SQL 评测回归的基础设施测试

覆盖评测 runner 的纯逻辑部分（用例加载、结果对比、SQL 规范化），
并保证评测集本身的健康度：每条期望 SQL 都能通过 SQL 守卫、
字段完整、标签可用。真实链路评测通过 run_eval.py 脚本执行
（涉及 LLM 与全套存储，不适合放进单元测试）。
"""

from decimal import Decimal
from pathlib import Path

import pytest

from app.core.sql_guard import SQLGuardError, guard_select_sql
from app.scripts.run_eval import (
    compare_results,
    load_cases,
    normalize_sql,
    normalize_value,
)

EVAL_CASES = Path("evals/nl2sql_cases.jsonl")


def load_all_cases() -> list[dict]:
    return load_cases(EVAL_CASES)


def test_case_count_in_range():
    """评测集规模在 50~100 条之间"""
    cases = load_all_cases()
    assert 50 <= len(cases) <= 100


def test_all_expected_sql_pass_guard():
    """每条期望 SQL 都是守卫放行的只读查询（评测集健康度底线）"""
    for case in load_all_cases():
        try:
            guard_select_sql(case["expected_sql"])
        except SQLGuardError as e:
            pytest.fail(f"用例 {case['id']} 的期望 SQL 未通过守卫: {e}")


def test_cases_cover_required_tags():
    """评测集覆盖题目要求的核心场景标签"""
    cases = load_all_cases()
    all_tags = {tag for case in cases for tag in case["tags"]}
    required = {"时间过滤", "退款", "渠道", "多表关联", "聚合排序", "空结果"}
    missing = required - all_tags
    assert not missing, f"评测集缺少场景标签: {missing}"


def test_case_ids_unique():
    cases = load_all_cases()
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))


def test_load_cases_tag_filter():
    """标签过滤与截断逻辑"""
    refund_cases = load_cases(EVAL_CASES, tags=["退款"])
    assert refund_cases, "退款标签应有用例"
    assert all("退款" in case["tags"] for case in refund_cases)
    limited = load_cases(EVAL_CASES, limit=5)
    assert len(limited) == 5


def test_normalize_value_precision():
    """Decimal 与 float 统一到 4 位小数精度，消除浮点噪声"""
    assert normalize_value(Decimal("123.456789")) == 123.4568
    assert normalize_value(123.456789) == 123.4568
    assert normalize_value("华北") == "华北"
    assert normalize_value(None) is None


def test_compare_results_bag_match():
    """行顺序与列别名差异不影响集合匹配"""
    expected = [{"total": 100.0}, {"total": 200.0}]
    actual = [{"amount": 200.0}, {"amount": 100.0}]
    comparison = compare_results(expected, actual)
    assert comparison["bag_match"]
    assert comparison["missing_count"] == 0
    assert comparison["extra_count"] == 0


def test_compare_results_alias_order_independent():
    """中文别名与英文别名排序不同时，同值结果仍应判等（列名排序陷阱）"""
    expected = [{"product_count": 15, "customer_count": 20}]
    actual = [{"商品总数": 15, "客户总数": 20}]
    comparison = compare_results(expected, actual)
    assert comparison["bag_match"]


def test_compare_results_diff():
    """缺失/多出行被正确统计并输出样例"""
    expected = [{"region": "华东", "total": 100.0}, {"region": "华北", "total": 50.0}]
    actual = [{"area": "华东", "total": 100.0}, {"area": "西南", "total": 30.0}]
    comparison = compare_results(expected, actual)
    assert not comparison["bag_match"]
    assert comparison["missing_count"] == 1
    assert comparison["extra_count"] == 1
    assert any("华北" in row for row in comparison["missing"])
    assert any("西南" in row for row in comparison["extra"])


def test_compare_results_ordered():
    """有序比较：顺序不同时 bag_match 成立但 ordered_match 为假"""
    expected = [{"q": "Q1", "n": 10}, {"q": "Q2", "n": 20}]
    actual = [{"quarter": "Q2", "n": 20}, {"quarter": "Q1", "n": 10}]
    comparison = compare_results(expected, actual)
    assert comparison["bag_match"]
    assert not comparison["ordered_match"]


def test_normalize_sql_whitespace_and_case():
    """SQL 规范化抹平空白/大小写差异，语义不同的 SQL 不相等"""
    a = "SELECT SUM(order_amount) FROM fact_order"
    b = "select   sum(order_amount)\n from fact_order"
    assert normalize_sql(a) == normalize_sql(b)
    c = "SELECT COUNT(*) FROM fact_order"
    assert normalize_sql(a) != normalize_sql(c)


def test_normalize_sql_unparseable_fallback():
    """解析失败的 SQL 退化为朴素规范化，不抛异常"""
    assert normalize_sql("not even sql !!!") == "not even sql !!!"
