"""
数仓 fixtures 生成器

把原来手写维护的 docker/mysql/dw.sql 升级成可重复生成的 Python 生成器：
- 固定随机种子，任何机器任何时间生成结果完全一致（可重复性）
- 时间覆盖 7 个连续季度（2025Q1 ~ 2026Q3），可测跨季度与时间过滤场景
- 新增 dim_channel 渠道维度表，fact_order 增加 channel_id 外键
- 新增 fact_refund 退款事实表：与 fact_order 按 order_id 关联，
  覆盖部分退款 / 全额退款 / 跨季度退款（季度末下单、次季退款）等边界场景
- 维度表数据（地区/客户）与原 dw.sql 完全一致，金额口径保持
  order_amount = 商品单价 × 数量 的不变量
- 知识库对齐商品（P016~P020，与 meta.product_knowledge active 记录同名同品牌）：
  走独立随机流追加订单，已有基础订单逐字节不变（路线 A：知识库×数仓实体打通）

产物：
- docker/mysql/dw.sql：完整 DDL + INSERT，供 MySQL 容器首次初始化使用
- --apply：把同样的语句直接应用到当前运行中的 MySQL（本地联调用）

时间边界约定：dim_date 覆盖到 2026-09-30 为止，2026Q4 无数据，
用于评测"查询超出数据范围返回空结果"的场景。
"""

import argparse
import asyncio
import random
from datetime import date, timedelta
from pathlib import Path

# 固定种子：fixtures 的核心要求是任何人任何时候生成结果都一致
SEED = 20250101

# 时间覆盖范围：2025Q1 ~ 2026Q3，共 7 个连续季度
START_DATE = date(2025, 1, 1)
END_DATE = date(2026, 9, 30)

DW_SQL_PATH = Path("docker/mysql/dw.sql")

# 每个季度的基础单量乘子：Q4 大促偏高，Q2 淡季偏低
QUARTER_MULTIPLIER = {
    (2025, 1): 1.00,
    (2025, 2): 0.85,
    (2025, 3): 0.95,
    (2025, 4): 1.35,
    (2026, 1): 1.10,
    (2026, 2): 0.90,
    (2026, 3): 1.00,
}

# 月度乘子：2 月春节低谷，11/12 月大促高峰
MONTH_MULTIPLIER = {2: 0.70, 11: 1.35, 12: 1.30}

# 与原 dw.sql 完全一致的地区维度，保持历史数据可比
DIM_REGION = [
    ("R001", "广东省", "华南", "中国"),
    ("R002", "浙江省", "华东", "中国"),
    ("R003", "四川省", "西南", "中国"),
    ("R004", "北京市", "华北", "中国"),
    ("R005", "上海市", "华东", "中国"),
    ("R006", "湖北省", "华中", "中国"),
]

# 与原 dw.sql 完全一致的客户维度
DIM_CUSTOMER = [
    ("C001", "李伟", "男", "黄金"), ("C002", "王芳", "女", "白银"),
    ("C003", "张敏", "女", "黄金"), ("C004", "刘洋", "男", "青铜"),
    ("C005", "陈静", "女", "铂金"), ("C006", "赵磊", "男", "白银"),
    ("C007", "黄秀英", "女", "青铜"), ("C008", "吴斌", "男", "黄金"),
    ("C009", "周燕", "女", "铂金"), ("C010", "徐浩", "男", "白银"),
    ("C011", "孙丽", "女", "黄金"), ("C012", "马强", "男", "青铜"),
    ("C013", "朱玲", "女", "白银"), ("C014", "胡杰", "男", "黄金"),
    ("C015", "高梅", "女", "铂金"), ("C016", "林峰", "男", "青铜"),
    ("C017", "何娜", "女", "白银"), ("C018", "郭涛", "男", "黄金"),
    ("C019", "邓慧", "女", "青铜"), ("C020", "曹瑞", "男", "铂金"),
]

# 与原 dw.sql 完全一致的商品维度 + 单价（元）
# 单价是金额不变量的基准：order_amount = 单价 × 数量
BASE_DIM_PRODUCT = [
    ("P001", "iPhone 15 Pro", "手机数码", "苹果", 8999.0),
    ("P002", "Galaxy S24 Ultra", "手机数码", "三星", 9499.0),
    ("P003", "Mate 60 Pro", "手机数码", "华为", 6999.0),
    ("P004", "戴森 V15 吸尘器", "家用电器", "戴森", 5499.0),
    ("P005", "美的空调 KFR-35GW", "家用电器", "美的", 3200.0),
    ("P006", "耐克 Air Max 270 运动鞋", "鞋靴", "耐克", 899.0),
    ("P007", "阿迪达斯 Ultraboost 跑鞋", "鞋靴", "阿迪达斯", 1299.0),
    ("P008", "优衣库 Heattech 保暖夹克", "服饰", "优衣库", 199.0),
    ("P009", "李维斯 501 牛仔裤", "服饰", "李维斯", 599.0),
    ("P010", "雀巢金牌速溶咖啡", "食品饮料", "雀巢", 25.0),
    ("P011", "蒙牛纯牛奶 250ml*12", "食品饮料", "蒙牛", 5.0),
    ("P012", "乐事原味薯片 150g", "休闲零食", "乐事", 5.0),
    ("P013", "奥利奥巧克力夹心饼干", "休闲零食", "奥利奥", 3.5),
    ("P014", "Kindle Paperwhite 电子书", "手机数码", "亚马逊", 1399.0),
    ("P015", "Instant Pot 多功能电压力锅", "家用电器", "Instant Pot", 899.0),
]

# 知识库对齐新增商品（路线 A）：名称/品牌/品类与 meta.product_knowledge 的
# active 记录逐字一致，使「知识库里有的商品真的能查到销量」成立。
# 单价取知识库 price_range 区间中值。
KB_DIM_PRODUCTS = [
    ("P016", "海尔电热水器 60L 变频速热", "家用电器", "海尔", 1949.0),
    ("P017", "三只松鼠 每日坚果 750g 混合装", "休闲零食", "三只松鼠", 99.9),
    ("P018", "FitPro 智能手表 Pro 血氧监测", "手机数码", "FitPro", 449.0),
    ("P019", "Redmi Note 15 Pro 5G 手机", "手机数码", "Redmi", 1749.0),
    ("P020", "Anker 安克移动电源 20000mAh 快充版", "手机数码", "Anker", 164.0),
]

DIM_PRODUCT = BASE_DIM_PRODUCT + KB_DIM_PRODUCTS

# 商品被下单的权重：低价高频商品权重高，数码家电单价高但频次低
# 注意：只含基础商品——新增的知识库商品走独立随机流（见 KB_PRODUCT_WEIGHTS），
# 保证已有订单的随机数序列不受影响（fixtures 稳定性约定）
PRODUCT_WEIGHTS = {
    "P001": 6, "P002": 5, "P003": 6, "P004": 5, "P005": 6,
    "P006": 8, "P007": 8, "P008": 9, "P009": 8,
    "P010": 12, "P011": 14, "P012": 14, "P013": 13, "P014": 7, "P015": 6,
}

# 知识库商品的独立下单权重与日单量基准（独立随机流，种子 SEED + 1）
KB_PRODUCT_WEIGHTS = {
    "P016": 5, "P017": 9, "P018": 7, "P019": 8, "P020": 10,
}
BASE_DAILY_ORDERS_KB = 0.5
# 新商品订单号从 902 起编号：901 保留给季度边界保障单
KB_ORDER_SEQ_START = 902

# 渠道维度：id 固定，保证与评测期望 SQL 稳定对应
DIM_CHANNEL = [
    ("CH01", "直营官网"),
    ("CH02", "天猫旗舰店"),
    ("CH03", "京东自营"),
    ("CH04", "抖音直播"),
    ("CH05", "线下门店"),
]

CHANNEL_WEIGHTS = {"CH01": 30, "CH02": 28, "CH03": 20, "CH04": 12, "CH05": 10}

# 地区下单权重：华东/华南业务重心更高
REGION_WEIGHTS = {"R001": 22, "R002": 30, "R003": 14, "R004": 19, "R005": 10, "R006": 5}

# 退款原因及权重
REFUND_REASONS = [
    ("质量问题", 30),
    ("七天无理由", 28),
    ("尺寸不合适", 15),
    ("发货延迟", 12),
    ("其他", 15),
]

# 基础日单量：乘以季节乘子后取整
BASE_DAILY_ORDERS = 1.8


def _weighted_choice(rng: random.Random, weighted: dict):
    """按权重随机挑选一个 key（样本小，直接累加即可，不需要别名法）"""
    total = sum(weighted.values())
    point = rng.uniform(0, total)
    acc = 0
    for key, weight in weighted.items():
        acc += weight
        if point <= acc:
            return key
    return key


def build_dim_date() -> list[dict]:
    """生成 START_DATE ~ END_DATE 每一天的日期维度行"""
    rows = []
    current = START_DATE
    while current <= END_DATE:
        quarter = (current.month - 1) // 3 + 1
        rows.append(
            {
                "date_id": int(current.strftime("%Y%m%d")),
                "year": current.year,
                "quarter": f"Q{quarter}",
                "month": current.month,
                "day": current.day,
            }
        )
        current += timedelta(days=1)
    return rows


def _daily_weight(day: date) -> float:
    """某天的期望单量权重 = 季度乘子 × 月度乘子 × 周末效应"""
    quarter = (day.month - 1) // 3 + 1
    weight = QUARTER_MULTIPLIER.get((day.year, quarter), 1.0)
    weight *= MONTH_MULTIPLIER.get(day.month, 1.0)
    # 周末下单略高； weekday() 5/6 是周六周日
    if day.weekday() >= 5:
        weight *= 1.2
    return weight


def _quantity_for(unit_price: float, rng: random.Random) -> int:
    """按商品价格档位生成合理的购买数量"""
    if unit_price <= 30:
        return rng.randint(5, 30)
    if unit_price <= 1500:
        return rng.randint(1, 3)
    return 1


def generate_kb_orders(rng_kb: random.Random) -> list[dict]:
    """知识库对齐商品（P016~P020）的订单流：独立随机流，追加在主订单流之后

    独立流的意义：主订单流的随机数序列不受新商品影响，已有 1252 单逐字节不变，
    满足 fixtures「历史数据可比」的稳定性约定。订单号从 902 起编号避开边界保障单。
    """
    orders = []
    product_weight = {p[0]: KB_PRODUCT_WEIGHTS[p[0]] for p in KB_DIM_PRODUCTS}
    unit_price = {p[0]: p[4] for p in KB_DIM_PRODUCTS}

    current = START_DATE
    while current <= END_DATE:
        expected = BASE_DAILY_ORDERS_KB * _daily_weight(current)
        count = int(expected)
        if rng_kb.random() < expected - count:
            count += 1

        for seq_offset in range(count):
            product_id = _weighted_choice(rng_kb, product_weight)
            qty = _quantity_for(unit_price[product_id], rng_kb)
            orders.append(
                {
                    "order_id": f"ORD{current.strftime('%Y%m%d')}{KB_ORDER_SEQ_START + seq_offset:03d}",
                    "customer_id": f"C{rng_kb.randint(1, 20):03d}",
                    "product_id": product_id,
                    "date_id": int(current.strftime("%Y%m%d")),
                    "region_id": _weighted_choice(rng_kb, REGION_WEIGHTS),
                    "channel_id": _weighted_choice(rng_kb, CHANNEL_WEIGHTS),
                    "order_quantity": qty,
                    "order_amount": round(unit_price[product_id] * qty, 2),
                }
            )
        current += timedelta(days=1)
    return orders


def generate_orders(rng: random.Random) -> list[dict]:
    """生成订单事实行：外键全部落在维度表范围内，金额 = 单价 × 数量"""
    orders = []
    product_weight = {p[0]: PRODUCT_WEIGHTS[p[0]] for p in BASE_DIM_PRODUCT}
    unit_price = {p[0]: p[4] for p in DIM_PRODUCT}

    current = START_DATE
    per_day_seq = 0
    prev_date_id = None
    while current <= END_DATE:
        if prev_date_id != int(current.strftime("%Y%m%d")):
            per_day_seq = 0
            prev_date_id = int(current.strftime("%Y%m%d"))

        expected = BASE_DAILY_ORDERS * _daily_weight(current)
        # 泊松式取整：期望值小数部分作为再生成一单的概率
        count = int(expected)
        if rng.random() < expected - count:
            count += 1

        for _ in range(count):
            per_day_seq += 1
            product_id = _weighted_choice(rng, product_weight)
            qty = _quantity_for(unit_price[product_id], rng)
            orders.append(
                {
                    "order_id": f"ORD{current.strftime('%Y%m%d')}{per_day_seq:03d}",
                    "customer_id": f"C{rng.randint(1, 20):03d}",
                    "product_id": product_id,
                    "date_id": prev_date_id,
                    "region_id": _weighted_choice(rng, REGION_WEIGHTS),
                    "channel_id": _weighted_choice(rng, CHANNEL_WEIGHTS),
                    "order_quantity": qty,
                    "order_amount": round(unit_price[product_id] * qty, 2),
                }
            )
        current += timedelta(days=1)

    # 边界保障：每个季度首日和末日各补一单，保证跨季度时间过滤场景有数据
    dim_date_ids = {row["date_id"] for row in build_dim_date()}
    quarter_edges = sorted(
        {
            (row["year"], row["quarter"])
            for row in build_dim_date()
        }
    )
    boundary_ids: list[int] = []
    for year, quarter in quarter_edges:
        quarter_dates = sorted(
            row["date_id"]
            for row in build_dim_date()
            if row["year"] == year and row["quarter"] == quarter
        )
        boundary_ids.extend([quarter_dates[0], quarter_dates[-1]])

    existing_dates = {o["date_id"] for o in orders}
    for date_id in boundary_ids:
        if date_id in existing_dates:
            continue
        product_id = _weighted_choice(rng, product_weight)
        qty = _quantity_for(unit_price[product_id], rng)
        orders.append(
            {
                "order_id": f"ORD{date_id}901",
                "customer_id": f"C{rng.randint(1, 20):03d}",
                "product_id": product_id,
                "date_id": date_id,
                "region_id": _weighted_choice(rng, REGION_WEIGHTS),
                "channel_id": _weighted_choice(rng, CHANNEL_WEIGHTS),
                "order_quantity": qty,
                "order_amount": round(unit_price[product_id] * qty, 2),
            }
        )
    assert all(o["date_id"] in dim_date_ids for o in orders)

    # 知识库对齐商品的独立订单流：追加在主流与边界保障之后，
    # 不占用主随机数序列（历史订单保持逐字节不变）
    rng_kb = random.Random(SEED + 1)
    kb_orders = generate_kb_orders(rng_kb)
    assert all(o["date_id"] in dim_date_ids for o in kb_orders)
    orders.extend(kb_orders)
    return orders


def _next_day(day: date, offset: int) -> date:
    return day + timedelta(days=offset)


def generate_refunds(rng: random.Random, orders: list[dict]) -> list[dict]:
    """生成退款事实行

    场景覆盖：
    - 部分退款（退款数量/金额小于订单）
    - 全额退款（数量金额等于订单）
    - 跨季度退款：季度末 10 天内的订单有较高概率把退款日期落到下个季度
    """
    unit_price = {p[0]: p[4] for p in DIM_PRODUCT}
    date_by_id = {row["date_id"]: row for row in build_dim_date()}
    refunds = []
    seq = 0

    quarter_last_days = set()
    for (year, quarter) in sorted({(d.year, (d.month - 1) // 3 + 1) for d in _iter_days()}):
        quarter_dates = [d for d in _iter_days() if d.year == year and (d.month - 1) // 3 + 1 == quarter]
        quarter_last_days.add(max(quarter_dates))

    for order in orders:
        order_date = date(order["date_id"] // 10000, order["date_id"] // 100 % 100, order["date_id"] % 100)
        # 季度末 10 天内的订单：高概率跨季度退款（落到下个季度）
        if order_date in quarter_last_days or (
            order_date.month in (3, 6, 9) and order_date.day >= 20
        ):
            cross_quarter = rng.random() < 0.45
        else:
            cross_quarter = False
        refund_probability = 0.35 if cross_quarter else 0.10
        if rng.random() > refund_probability:
            continue

        # 退款日期：下单后 3~25 天，且必须落在 dim_date 覆盖范围内
        refund_date = _next_day(order_date, rng.randint(3, 25))
        if refund_date > END_DATE:
            if not cross_quarter:
                continue
            # 跨季度强制场景：把退款日拉回范围内最后一个季度
            refund_date = END_DATE - timedelta(days=rng.randint(1, 10))
        if refund_date < order_date:
            continue

        seq += 1
        # 全额退款概率 0.3，其余为部分退款
        full_refund = rng.random() < 0.3
        refund_qty = order["order_quantity"] if full_refund else rng.randint(1, order["order_quantity"])
        refunds.append(
            {
                "refund_id": f"REF{seq:05d}",
                "order_id": order["order_id"],
                "refund_date_id": int(refund_date.strftime("%Y%m%d")),
                "refund_quantity": refund_qty,
                "refund_amount": round(unit_price[order["product_id"]] * refund_qty, 2),
                "refund_reason": _weighted_choice(rng, dict(REFUND_REASONS)),
            }
        )

    # 一单一退款即可满足评测需求；若同一订单被抽中两次会破坏这个约定，去重保护
    seen = set()
    unique_refunds = []
    for refund in refunds:
        if refund["order_id"] in seen:
            continue
        seen.add(refund["order_id"])
        unique_refunds.append(refund)
    assert all(r["refund_date_id"] in date_by_id for r in unique_refunds)
    return unique_refunds


def _iter_days():
    current = START_DATE
    while current <= END_DATE:
        yield current
        current += timedelta(days=1)


def _sql_value(value) -> str:
    """把 Python 值渲染成 SQL 字面量"""
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _insert_batch(table: str, columns: list[str], rows: list[tuple], batch_size: int = 100) -> list[str]:
    """把行列表渲染成分批的 INSERT 语句，避免单条语句过长"""
    statements = []
    for start in range(0, len(rows), batch_size):
        chunk = rows[start : start + batch_size]
        values = ",\n       ".join(
            "(" + ", ".join(_sql_value(v) for v in row) + ")" for row in chunk
        )
        statements.append(
            f"INSERT INTO {table} ({', '.join(columns)})\nVALUES\n{values};"
        )
    return statements


def build_statements() -> list[str]:
    """构建 dw 库的全部 DDL + INSERT 语句（与 dw.sql 文件内容一致）

    任何依赖顺序：先维度后事实；语句列表顺序即执行顺序。
    """
    rng = random.Random(SEED)
    dim_date = build_dim_date()
    orders = generate_orders(rng)
    refunds = generate_refunds(rng, orders)

    statements: list[str] = [
        "DROP TABLE IF EXISTS fact_refund;",
        "DROP TABLE IF EXISTS fact_order;",
        "DROP TABLE IF EXISTS dim_channel;",
        "DROP TABLE IF EXISTS dim_date;",
        "DROP TABLE IF EXISTS dim_product;",
        "DROP TABLE IF EXISTS dim_customer;",
        "DROP TABLE IF EXISTS dim_region;",
        """
CREATE TABLE dim_region
(
    region_id   VARCHAR(20) PRIMARY KEY,
    province    VARCHAR(50),
    region_name VARCHAR(50),
    country     VARCHAR(50)
);""",
        _insert_batch("dim_region", ["region_id", "province", "region_name", "country"], DIM_REGION)[0],
        """
CREATE TABLE dim_customer
(
    customer_id   VARCHAR(20) PRIMARY KEY,
    customer_name VARCHAR(50),
    gender        VARCHAR(10),
    member_level  VARCHAR(20)
);""",
        _insert_batch("dim_customer", ["customer_id", "customer_name", "gender", "member_level"], DIM_CUSTOMER)[0],
        """
CREATE TABLE dim_product
(
    product_id   VARCHAR(20) PRIMARY KEY,
    product_name VARCHAR(200),
    category     VARCHAR(50),
    brand        VARCHAR(50)
);""",
        _insert_batch("dim_product", ["product_id", "product_name", "category", "brand"], [p[:4] for p in DIM_PRODUCT])[0],
        """
CREATE TABLE dim_channel
(
    channel_id   VARCHAR(20) PRIMARY KEY,
    channel_name VARCHAR(50)
);""",
        _insert_batch("dim_channel", ["channel_id", "channel_name"], DIM_CHANNEL)[0],
        """
CREATE TABLE dim_date
(
    date_id INT PRIMARY KEY,
    year    INT,
    quarter VARCHAR(2),
    month   INT,
    day     INT
);""",
        *_insert_batch("dim_date", ["date_id", "year", "quarter", "month", "day"], [tuple(row.values()) for row in dim_date]),
        """
CREATE TABLE fact_order
(
    order_id       VARCHAR(30) PRIMARY KEY,
    customer_id    VARCHAR(20),
    product_id     VARCHAR(20),
    date_id        INT,
    region_id      VARCHAR(20),
    channel_id     VARCHAR(20),
    order_quantity INT,
    order_amount   FLOAT
);""",
        *_insert_batch(
            "fact_order",
            ["order_id", "customer_id", "product_id", "date_id", "region_id", "channel_id", "order_quantity", "order_amount"],
            [tuple(o.values()) for o in orders],
        ),
        """
CREATE TABLE fact_refund
(
    refund_id       VARCHAR(30) PRIMARY KEY,
    order_id        VARCHAR(30),
    refund_date_id  INT,
    refund_quantity INT,
    refund_amount   FLOAT,
    refund_reason   VARCHAR(50)
);""",
        *_insert_batch(
            "fact_refund",
            ["refund_id", "order_id", "refund_date_id", "refund_quantity", "refund_amount", "refund_reason"],
            [tuple(r.values()) for r in refunds],
        ),
    ]
    return statements


def render_dw_sql() -> str:
    """渲染完整 dw.sql 文件内容（保留原文件头部的库创建与授权语句）"""
    header = """SET NAMES utf8mb4;

CREATE DATABASE IF NOT EXISTS dw DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;
GRANT ALL PRIVILEGES ON dw.* TO 'didilili'@'%';
USE dw;
"""
    return header + "\n".join(build_statements()) + "\n"


async def apply_to_mysql() -> None:
    """把生成语句直接应用到运行中的 MySQL（本地联调，不重启容器）"""
    import asyncmy

    from app.conf.app_config import app_config

    # 建表写数仓需要写权限账号；.env 里的 db_dw 是只读账号（纵深防御），
    # 生成器属于初始化运维动作，使用 meta 库的读写账号（对 dw.* 有 ALL 权限）
    db = app_config.db_meta
    conn = await asyncmy.connect(
        host=db.host, port=db.port, user=db.user,
        password=db.password, db="dw", charset="utf8mb4",
    )
    try:
        statements = ["SET NAMES utf8mb4;"] + build_statements()
        async with conn.cursor() as cur:
            for statement in statements:
                await cur.execute(statement)
        await conn.commit()
        print(f"已应用 {len(statements)} 条语句到 dw 库")
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="生成可重复的数仓 fixtures")
    parser.add_argument("--apply", action="store_true", help="同时应用到运行中的 MySQL")
    parser.add_argument("--out", default=str(DW_SQL_PATH), help="dw.sql 输出路径")
    args = parser.parse_args()

    content = render_dw_sql()
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8", newline="\n")
    print(f"dw.sql 已写入 {out_path}（{len(content)} 字符）")

    if args.apply:
        asyncio.run(apply_to_mysql())


if __name__ == "__main__":
    main()
