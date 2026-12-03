"""
数仓 fixtures 生成器的可重复性与数据完整性测试

fixtures 的核心约束：固定种子生成 → 结果完全一致 → 外键/金额不变量成立。
这些测试不依赖真实 MySQL，全部在内存数据上断言。
"""

import random

from app.scripts.generate_dw_fixtures import (
    DIM_CHANNEL,
    DIM_PRODUCT,
    DIM_REGION,
    END_DATE,
    KB_DIM_PRODUCTS,
    SEED,
    START_DATE,
    build_dim_date,
    build_statements,
    generate_orders,
    generate_refunds,
)


def make_data():
    """按生成器的真实组装顺序造一批数据（与 build_statements 完全一致）"""
    rng = random.Random(SEED)
    dim_date = build_dim_date()
    orders = generate_orders(rng)
    refunds = generate_refunds(rng, orders)
    return dim_date, orders, refunds


def test_deterministic_generation():
    """同种子两次生成，语句列表完全一致（可重复性）"""
    assert build_statements() == build_statements()


def test_quarter_coverage():
    """时间维度覆盖 7 个连续季度（2025Q1 ~ 2026Q3）"""
    dim_date = build_dim_date()
    quarters = sorted({(row["year"], row["quarter"]) for row in dim_date})
    assert len(quarters) == 7
    assert quarters[0] == (2025, "Q1")
    assert quarters[-1] == (2026, "Q3")
    # 日期连续：行数 = 天数
    delta = (END_DATE - START_DATE).days + 1
    assert len(dim_date) == delta


def test_foreign_key_integrity():
    """订单/退款的外键必须全部落在维度表范围内"""
    dim_date, orders, refunds = make_data()
    date_ids = {row["date_id"] for row in dim_date}
    region_ids = {r[0] for r in DIM_REGION}
    channel_ids = {c[0] for c in DIM_CHANNEL}
    product_ids = {p[0] for p in DIM_PRODUCT}
    order_ids = {o["order_id"] for o in orders}

    assert all(o["date_id"] in date_ids for o in orders)
    assert all(o["region_id"] in region_ids for o in orders)
    assert all(o["channel_id"] in channel_ids for o in orders)
    assert all(o["product_id"] in product_ids for o in orders)
    assert all(r["order_id"] in order_ids for r in refunds)
    assert all(r["refund_date_id"] in date_ids for r in refunds)


def test_amount_invariant():
    """金额不变量：订单金额 = 单价 × 数量；退款金额 ≤ 订单金额"""
    _, orders, refunds = make_data()
    unit_price = {p[0]: p[4] for p in DIM_PRODUCT}
    order_by_id = {o["order_id"]: o for o in orders}

    for order in orders:
        expected = round(unit_price[order["product_id"]] * order["order_quantity"], 2)
        assert order["order_amount"] == expected

    for refund in refunds:
        order = order_by_id[refund["order_id"]]
        assert refund["refund_amount"] <= order["order_amount"]
        # 退款金额同样满足单价 × 退款数量的不变量
        expected = round(
            unit_price[order["product_id"]] * refund["refund_quantity"], 2
        )
        assert refund["refund_amount"] == expected


def test_cross_quarter_refunds_exist():
    """跨季度退款场景必须存在（季度末下单、次季退款）"""
    dim_date, orders, refunds = make_data()
    date_lookup = {row["date_id"]: row for row in dim_date}

    def quarter_of(date_id: int) -> tuple:
        row = date_lookup[date_id]
        return (row["year"], row["quarter"])

    order_date_lookup = {o["order_id"]: o["date_id"] for o in orders}
    cross = [
        r
        for r in refunds
        if quarter_of(r["refund_date_id"]) != quarter_of(order_date_lookup[r["order_id"]])
    ]
    assert len(cross) >= 10, f"跨季度退款只有 {len(cross)} 笔，边界场景不足"


def test_boundary_dates_have_orders():
    """每个季度的首日和末日都有订单，保证跨季度时间过滤有数据"""
    dim_date, orders, _ = make_data()
    quarter_dates: dict[tuple, list[int]] = {}
    for row in dim_date:
        quarter_dates.setdefault((row["year"], row["quarter"]), []).append(row["date_id"])
    order_dates = {o["date_id"] for o in orders}
    for dates in quarter_dates.values():
        assert min(dates) in order_dates
        assert max(dates) in order_dates


def test_channel_distribution_and_scale():
    """订单量达到评测要求的规模，且每个渠道都有订单（渠道维度可用）"""
    _, orders, refunds = make_data()
    assert len(orders) >= 800
    assert len(refunds) >= 60
    channel_ids = {o["channel_id"] for o in orders}
    assert channel_ids == {c[0] for c in DIM_CHANNEL}


def test_kb_products_have_orders():
    """知识库对齐商品（P016+）必须有订单，且覆盖全部 7 个季度

    这是「知识库里有的商品真的能查到销量」的数据前提（路线 A）。
    """
    dim_date, orders, _ = make_data()
    kb_ids = {p[0] for p in KB_DIM_PRODUCTS}
    kb_orders = [o for o in orders if o["product_id"] in kb_ids]

    # 每个知识库商品都有订单
    assert {o["product_id"] for o in kb_orders} == kb_ids

    # 知识库商品订单覆盖全部季度（任一季度提问都不落空）
    date_lookup = {row["date_id"]: row for row in dim_date}
    quarters_with_kb = {
        (date_lookup[o["date_id"]]["year"], date_lookup[o["date_id"]]["quarter"])
        for o in kb_orders
    }
    all_quarters = {(row["year"], row["quarter"]) for row in dim_date}
    assert quarters_with_kb == all_quarters


def test_new_tables_in_statements():
    """生成的 SQL 包含新表 DDL 与渠道列，供全新部署的 MySQL 初始化"""
    statements = build_statements()
    joined = "\n".join(statements)
    assert "CREATE TABLE fact_refund" in joined
    assert "CREATE TABLE dim_channel" in joined
    assert "channel_id" in joined
    assert "refund_reason" in joined
    # 语句列表不含分号拼接的多语句（每条语句以分号结尾但不内嵌分号）
    for statement in statements:
        assert statement.count(";") <= 1
