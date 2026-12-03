"""
数据导入流水线单元测试（解析 / 表头映射 / 行级校验，不依赖数据库）

数据库相关的一致性检查与事务导入由端到端验证覆盖（需要运行中的 MySQL）。
"""

import io

import pytest

from app.services.data_import.parser import FileParseError, parse_upload
from app.services.data_import.registry import get_spec, list_targets
from app.services.data_import.spec import (
    make_date_id_validator,
    non_negative_float_validator,
    positive_int_validator,
)

# ---------------------------------------------------------------------------
# 测试工具
# ---------------------------------------------------------------------------


def build_csv(rows: list[list[str]], encoding: str = "utf-8", delimiter: str = ",") -> bytes:
    """构造 CSV 字节流（首行表头）"""

    lines = [delimiter.join(row) for row in rows]
    return ("\n".join(lines) + "\n").encode(encoding)


def build_xlsx(rows: list[list[object]]) -> bytes:
    """用 openpyxl 在内存里构造 XLSX 字节流"""

    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


VALID_HEADER = ["订单号", "客户ID", "商品ID", "下单日期", "区域ID", "渠道ID", "数量", "金额"]

VALID_ROW = ["ORD20250601001", "C001", "P001", "20250601", "R001", "CH01", "3", "199.50"]


def spec():
    """fact_order 导入规格"""

    return get_spec("fact_order")


# ---------------------------------------------------------------------------
# 文件解析
# ---------------------------------------------------------------------------


class TestParser:
    def test_csv_utf8_with_chinese_headers(self):
        parsed = parse_upload("orders.csv", build_csv([VALID_HEADER, VALID_ROW]))
        assert parsed.headers == VALID_HEADER
        assert parsed.rows == [VALID_ROW]
        assert parsed.data_row_numbers == [2]

    def test_csv_gbk_encoding(self):
        parsed = parse_upload("orders.csv", build_csv([VALID_HEADER, VALID_ROW], encoding="gbk"))
        assert parsed.headers[0] == "订单号"

    def test_csv_utf8_bom(self):
        raw = build_csv([VALID_HEADER, VALID_ROW]).decode("utf-8").encode("utf-8-sig")
        parsed = parse_upload("orders.csv", raw)
        assert parsed.headers[0] == "订单号"

    def test_csv_tab_delimiter(self):
        parsed = parse_upload("orders.tsv.csv", build_csv([VALID_HEADER, VALID_ROW], delimiter="\t"))
        assert parsed.headers == VALID_HEADER

    def test_csv_blank_trailing_rows_skipped(self):
        raw = build_csv([VALID_HEADER, VALID_ROW, ["", "", "", "", "", "", "", ""]])
        parsed = parse_upload("orders.csv", raw)
        assert len(parsed.rows) == 1

    def test_csv_bad_encoding_rejected(self):
        # latin-1 高位字节既不是合法 UTF-8 也不是合法 GBK
        with pytest.raises(FileParseError, match="编码"):
            parse_upload("orders.csv", b"\xff\xfe\x81\x40order")

    def test_empty_file_rejected(self):
        with pytest.raises(FileParseError, match="为空"):
            parse_upload("orders.csv", b"")

    def test_unsupported_extension(self):
        with pytest.raises(FileParseError, match="仅支持"):
            parse_upload("orders.json", b"[]")

    def test_xlsx_basic(self):
        data = build_xlsx([VALID_HEADER, VALID_ROW])
        parsed = parse_upload("orders.xlsx", data)
        assert parsed.headers == VALID_HEADER
        assert parsed.rows[0][6] == "3"  # 数字单元格 3 -> "3"（不是 3.0）
        assert parsed.data_row_numbers == [2]

    def test_xlsx_row_limit(self):
        rows = [VALID_HEADER] + [VALID_ROW] * 50_001
        with pytest.raises(FileParseError, match="上限"):
            parse_upload("orders.xlsx", build_xlsx(rows))


# ---------------------------------------------------------------------------
# 表头映射
# ---------------------------------------------------------------------------


class TestHeaderMapping:
    def test_chinese_aliases_map(self):
        mapping, ignored, issues = spec().map_headers(VALID_HEADER)
        assert issues == []
        assert set(mapping) == {
            "order_id", "customer_id", "product_id", "date_id",
            "region_id", "channel_id", "order_quantity", "order_amount",
        }
        assert ignored == []

    def test_english_headers_map(self):
        headers = [
            "order_no", "customer_no", "sku", "order_date",
            "region_id", "channel", "qty", "amount",
        ]
        mapping, _, issues = spec().map_headers(headers)
        assert issues == []
        assert mapping["order_id"] == 0
        assert mapping["order_quantity"] == 6

    def test_missing_required_column(self):
        headers = VALID_HEADER[:7]  # 缺「金额」
        _, _, issues = spec().map_headers(headers)
        assert len(issues) == 1
        assert "order_amount" in issues[0].message

    def test_ambiguous_alias_rejected(self):
        headers = [VALID_HEADER[0], VALID_HEADER[1], "订单编号"] + VALID_HEADER[2:]
        _, _, issues = spec().map_headers(headers)
        assert len(issues) == 1
        assert "都映射到" in issues[0].message

    def test_unknown_columns_reported_as_ignored(self):
        headers = VALID_HEADER + ["备注"]
        _, ignored, issues = spec().map_headers(headers)
        assert issues == []
        assert ignored == ["备注"]

    def test_case_and_space_insensitive(self):
        headers = ["Order ID", "CustomerID", "SKU", "OrderDate", "RegionID", "ChannelID", "Qty", "Amount"]
        mapping, _, issues = spec().map_headers(headers)
        assert issues == []
        assert set(mapping) == {c.name for c in spec().columns}


# ---------------------------------------------------------------------------
# 行级转换与校验
# ---------------------------------------------------------------------------


def coerce_single(row: list[str]):
    """映射 + 转换单行，返回 (values, issues)"""

    mapping, _, issues = spec().map_headers(VALID_HEADER)
    assert issues == []
    return spec().coerce_row(2, mapping, row)


class TestRowValidation:
    def test_valid_row_converts_types(self):
        values, issues = coerce_single(VALID_ROW)
        assert issues == []
        assert values["order_id"] == "ORD20250601001"
        assert values["date_id"] == 20250601
        assert values["order_quantity"] == 3
        assert values["order_amount"] == 199.5

    def test_thousands_separator_tolerated(self):
        values, issues = coerce_single(
            ["ORD001", "C001", "P001", "20250601", "R001", "CH01", "1,000", "1,234.56"]
        )
        assert issues == []
        assert values["order_quantity"] == 1000
        assert values["order_amount"] == 1234.56

    def test_int_float_value_accepted(self):
        values, issues = coerce_single(
            ["ORD001", "C001", "P001", "20250601", "R001", "CH01", "3.0", "199"]
        )
        assert issues == []
        assert values["order_quantity"] == 3
        assert values["order_amount"] == 199.0

    def test_missing_required_cell(self):
        _, issues = coerce_single(["", "C001", "P001", "20250601", "R001", "CH01", "3", "100"])
        assert len(issues) == 1
        assert issues[0].row == 2
        assert issues[0].field == "order_id"

    def test_non_int_quantity(self):
        _, issues = coerce_single(
            ["ORD001", "C001", "P001", "20250601", "R001", "CH01", "三件", "100"]
        )
        assert issues[0].field == "order_quantity"
        assert "整数" in issues[0].message

    def test_non_positive_quantity(self):
        _, issues = coerce_single(
            ["ORD001", "C001", "P001", "20250601", "R001", "CH01", "0", "100"]
        )
        assert any(i.field == "order_quantity" for i in issues)

    def test_negative_amount(self):
        _, issues = coerce_single(
            ["ORD001", "C001", "P001", "20250601", "R001", "CH01", "1", "-50.00"]
        )
        assert any(i.field == "order_amount" and "负数" in i.message for i in issues)

    @pytest.mark.parametrize("bad_date", ["20250230", "20251301", "2025-06-01", "202506"])
    def test_invalid_dates(self, bad_date):
        _, issues = coerce_single(
            ["ORD001", "C001", "P001", bad_date, "R001", "CH01", "1", "100"]
        )
        assert any(i.field == "date_id" for i in issues)

    def test_all_errors_collected_in_one_pass(self):
        # 一行同时错三个字段：错误一次性全部报告（不 fail-fast）
        _, issues = coerce_single(
            ["", "C001", "P001", "20250230", "R001", "CH01", "-2", "abc"]
        )
        fields = {issue.field for issue in issues}
        assert fields == {"order_id", "date_id", "order_quantity", "order_amount"}


# ---------------------------------------------------------------------------
# 全文件校验与 INSERT 语句
# ---------------------------------------------------------------------------


class TestValidateFile:
    def test_valid_file_aggregates_row_numbers(self):
        rows = [VALID_HEADER, VALID_ROW,
                ["ORD002", "C002", "P002", "20250602", "R002", "CH02", "1", "0"]]
        parsed = parse_upload("orders.csv", build_csv(rows))
        row_values, mapping_issues, ignored, row_issues = spec().validate_file(parsed)
        assert mapping_issues == [] and row_issues == [] and ignored == []
        assert row_values[2]["order_id"] == "ORD20250601001"
        assert row_values[3]["order_id"] == "ORD002"

    def test_error_rows_keep_physical_numbers(self):
        rows = [VALID_HEADER, VALID_ROW, ["", "C002", "P002", "20250602", "R002", "CH02", "1", "1"]]
        parsed = parse_upload("orders.csv", build_csv(rows))
        _, _, _, row_issues = spec().validate_file(parsed)
        assert row_issues[0].row == 3

    def test_mapping_failure_short_circuits(self):
        rows = [VALID_HEADER[:4]]
        parsed = parse_upload("orders.csv", build_csv(rows))
        row_values, mapping_issues, _, row_issues = spec().validate_file(parsed)
        assert row_values == {}
        assert len(mapping_issues) == 4  # 缺 4 个必填列
        assert row_issues == []

    def test_insert_sql_whitelist_only(self):
        sql = spec().insert_sql(["order_id", "customer_id", "evil; DROP TABLE x"])
        assert "evil" not in sql
        assert sql.startswith("INSERT INTO fact_order (")
        assert "order_id" in sql


# ---------------------------------------------------------------------------
# 校验器工具与注册表
# ---------------------------------------------------------------------------


class TestValidatorsAndRegistry:
    def test_positive_int_validator(self):
        assert positive_int_validator("qty", 0) is not None
        assert positive_int_validator("qty", -1) is not None
        assert positive_int_validator("qty", 5) is None

    def test_non_negative_float_validator(self):
        assert non_negative_float_validator("amount", -0.01) is not None
        assert non_negative_float_validator("amount", 0) is None

    def test_date_id_validator(self):
        validator = make_date_id_validator("日期")
        assert validator("date_id", 20250601) is None
        assert validator("date_id", 20250230) is not None  # 不存在的日期
        assert validator("date_id", 2025060) is not None  # 位数不足

    def test_registry_contains_fact_order(self):
        targets = list_targets()
        keys = {t["key"] for t in targets}
        assert "fact_order" in keys
        assert get_spec("fact_order").pk_column == "order_id"
        assert get_spec("not_exists") is None
