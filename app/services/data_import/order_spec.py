"""
fact_order（订单事实表）导入规格

字段口径与 docker/mysql/dw.sql 中的建表语句一一对应：
order_id / customer_id / product_id / date_id / region_id / channel_id /
order_quantity / order_amount。

表头别名覆盖国内业务系统导出的常见叫法（中文表头 + 常见英文变体），
标准字段名本身无需写进 aliases（match_header 已含标准名匹配）。
"""

from app.services.data_import.spec import (
    ColumnSpec,
    FkCheck,
    TableImportSpec,
    make_date_id_validator,
    non_negative_float_validator,
    positive_int_validator,
)

_FACT_ORDER_SPEC = TableImportSpec(
    key="fact_order",
    display_name="订单事实表",
    target_table="fact_order",
    pk_column="order_id",
    insert_hint="8 个字段：订单号、客户ID、商品ID、下单日期(YYYYMMDD)、区域ID、渠道ID、数量、金额",
    columns=[
        ColumnSpec(
            name="order_id",
            label="订单号",
            ctype=str,
            max_len=30,
            aliases=("订单编号", "订单id", "订单no", "单号", "order_no", "order_number"),
        ),
        ColumnSpec(
            name="customer_id",
            label="客户ID",
            ctype=str,
            max_len=20,
            aliases=("客户编号", "客户id", "会员id", "会员编号", "customer_no"),
        ),
        ColumnSpec(
            name="product_id",
            label="商品ID",
            ctype=str,
            max_len=20,
            aliases=("商品编号", "商品id", "商品编码", "sku", "sku_id", "product_no"),
        ),
        ColumnSpec(
            name="date_id",
            label="下单日期",
            ctype=int,
            aliases=("订单日期", "下单日期id", "日期", "销售日期", "order_date", "date"),
            validators=(make_date_id_validator("下单日期"),),
        ),
        ColumnSpec(
            name="region_id",
            label="区域ID",
            ctype=str,
            max_len=20,
            aliases=("区域编号", "区域id", "地区id", "地区编号", "region_no"),
        ),
        ColumnSpec(
            name="channel_id",
            label="渠道ID",
            ctype=str,
            max_len=20,
            aliases=("渠道编号", "渠道id", "渠道", "channel", "channel_no"),
        ),
        ColumnSpec(
            name="order_quantity",
            label="订单数量",
            ctype=int,
            aliases=("数量", "购买数量", "商品数量", "件数", "qty", "quantity"),
            validators=(positive_int_validator,),
        ),
        ColumnSpec(
            name="order_amount",
            label="订单金额",
            ctype=float,
            aliases=("金额", "订单金额元", "销售额", "实付金额", "amount", "total_amount"),
            validators=(non_negative_float_validator,),
        ),
    ],
    fk_checks=[
        FkCheck(
            column="product_id",
            dim_table="dim_product",
            dim_column="product_id",
            label="商品维度 dim_product",
        ),
        FkCheck(
            column="customer_id",
            dim_table="dim_customer",
            dim_column="customer_id",
            label="客户维度 dim_customer",
        ),
        FkCheck(
            column="region_id",
            dim_table="dim_region",
            dim_column="region_id",
            label="区域维度 dim_region",
        ),
        FkCheck(
            column="channel_id",
            dim_table="dim_channel",
            dim_column="channel_id",
            label="渠道维度 dim_channel",
        ),
        FkCheck(
            column="date_id",
            dim_table="dim_date",
            dim_column="date_id",
            label="日期维度 dim_date",
        ),
    ],
)


def get_fact_order_spec() -> TableImportSpec:
    """返回 fact_order 导入规格（registry 通过本函数取实例，便于单测打桩）"""

    return _FACT_ORDER_SPEC
