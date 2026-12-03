"""
上传文件解析：CSV / XLSX -> ParsedFile

职责边界：只做「字节 -> 表头 + 字符串行」的结构还原，不涉及任何业务字段
校验（那是 spec 层的职责）。解析失败按文件级问题报告，附带可读原因。

CSV 编码探测按国内业务系统导出的常见顺序尝试：utf-8-sig（含 BOM / 纯 utf-8）
-> gbk（Excel「CSV UTF-8」之外的默认中文导出）；分隔符在逗号/制表符/分号间
自动识别。XLSX 用 openpyxl 只读第一个工作表。
"""

import csv
import io
from dataclasses import dataclass, field

# 解析上限：单文件行数（几百行典型量级，这里留出充足余量挡住误传大文件）
MAX_ROWS = 50_000


class FileParseError(Exception):
    """文件级解析失败：编码、格式、结构问题，message 可直接展示给用户"""


@dataclass
class ParsedFile:
    """解析后的表格结构；rows 中每行是与表头等长的原始字符串列表"""

    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    # 文件格式标记（csv / xlsx），写导入日志用
    file_type: str = "csv"

    @property
    def data_row_numbers(self) -> list[int]:
        """数据行在文件中的物理行号：表头是第 1 行，数据从第 2 行开始；XLSX 同理"""

        return list(range(2, 2 + len(self.rows)))


def _decode_csv(data: bytes) -> str:
    """按常见编码顺序解码 CSV 字节；全部失败时给出明确报错"""

    errors: list[str] = []
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError as exc:
            errors.append(f"{encoding}（{exc.reason}）")
    raise FileParseError(
        "文件编码无法识别：既不是 UTF-8 也不是 GBK，"
        "请用 Excel 另存为「CSV UTF-8」后重新上传。已尝试：" + "、".join(errors)
    )


def _sniff_delimiter(sample_text: str) -> str:
    """在前几行里统计候选分隔符，取出现最多者为分隔符（单字符引号包裹场景足够可靠）"""

    sample = sample_text[:8_000]
    candidates = (",", "\t", ";")
    counts = {candidate: sample.count(candidate) for candidate in candidates}
    best = max(candidates, key=lambda candidate: counts[candidate])
    if counts[best] == 0:
        # 一行一列的退化文件也允许通过（后续字段缺失校验会拒绝）
        return ","
    return best


def _parse_csv(data: bytes) -> ParsedFile:
    """解析 CSV：解码 -> 分隔符识别 -> csv 模块逐行还原"""

    text = _decode_csv(data)
    delimiter = _sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)

    parsed = ParsedFile(file_type="csv")
    for row in reader:
        if not parsed.headers:
            parsed.headers = [cell.strip() for cell in row]
            continue
        # 完全空行跳过（业务导出文件末尾常见），不算数据也不算错误
        if not any(cell.strip() for cell in row):
            continue
        if len(parsed.rows) >= MAX_ROWS:
            raise FileParseError(f"文件数据超过 {MAX_ROWS} 行上限，请拆分后分批导入")
        # 行长短不齐时补空列，单元格数量交由字段校验阶段处理
        row = row + [""] * (len(parsed.headers) - len(row))
        parsed.rows.append(row[: len(parsed.headers)])

    if not parsed.headers:
        raise FileParseError("文件内容为空：未找到表头行")
    return parsed


def _parse_xlsx(data: bytes) -> ParsedFile:
    """解析 XLSX：只读第一个工作表；单元格统一转字符串，数字去掉无意义的小数尾零"""

    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - 环境缺依赖时给出可读提示
        raise FileParseError("服务端缺少 openpyxl 依赖，无法解析 XLSX 文件") from exc

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise FileParseError(f"XLSX 文件无法解析：{exc}") from exc

    try:
        sheet = workbook.worksheets[0]
        parsed = ParsedFile(file_type="xlsx")
        for index, excel_row in enumerate(sheet.iter_rows(values_only=True)):
            cells = [_cell_to_str(value) for value in excel_row]
            if index == 0:
                parsed.headers = [cell.strip() for cell in cells]
                continue
            if not any(cell.strip() for cell in cells):
                continue
            if len(parsed.rows) >= MAX_ROWS:
                raise FileParseError(f"文件数据超过 {MAX_ROWS} 行上限，请拆分后分批导入")
            cells = cells + [""] * (len(parsed.headers) - len(cells))
            parsed.rows.append(cells[: len(parsed.headers)])
    finally:
        workbook.close()

    if not parsed.headers:
        raise FileParseError("文件内容为空：未找到表头行")
    return parsed


def _cell_to_str(value) -> str:
    """openpyxl 单元格转字符串：None -> 空串；浮点数 8.0 -> '8'，避免数量/日期被读成小数"""

    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def parse_upload(file_name: str, data: bytes) -> ParsedFile:
    """按扩展名分发解析；未知扩展名直接报文件级错误"""

    lowered = file_name.lower()
    if lowered.endswith(".csv"):
        return _parse_csv(data)
    if lowered.endswith(".xlsx"):
        return _parse_xlsx(data)
    if lowered.endswith(".xls"):
        raise FileParseError("暂不支持旧版 .xls 格式，请另存为 .xlsx 或 .csv 后上传")
    raise FileParseError("不支持的文件格式：仅支持 .csv 与 .xlsx")
