"""
数据导入的问题定位与结果结构

错误定位原则：每条问题都能回答「错在哪一行、哪个字段、原值是什么、为什么错」。
单行校验问题逐行报告；一致性类问题（主键冲突、外键缺失）按冲突值分组报告并
附带受影响行号，避免几百行重复同样错误时刷屏。
"""

from dataclasses import dataclass, field


@dataclass
class ImportIssue:
    """一条导入问题（错误或提示），row 为文件中的物理行号（表头为第 1 行）"""

    message: str
    # 单行问题才有 row/field/value；文件级与分组问题为 None
    row: int | None = None
    field: str | None = None
    value: str | None = None

    def to_dict(self) -> dict:
        """序列化为 API 响应结构"""

        return {
            "row": self.row,
            "field": self.field,
            "value": self.value,
            "message": self.message,
        }


@dataclass
class ImportOutcome:
    """一次导入的完整结果（成功或被拒绝都产生该结构，供日志与响应共用）"""

    target: str
    file_name: str
    batch_id: str
    total_rows: int = 0
    inserted_rows: int = 0
    success: bool = False
    # 拒绝原因（严格策略下非空即拒绝）
    issues: list[ImportIssue] = field(default_factory=list)
    # 无法识别而被忽略的表头列（不算错误，但反馈给用户确认没有映射错）
    ignored_headers: list[str] = field(default_factory=list)
    duration_ms: int = 0

    @property
    def error_count(self) -> int:
        return len(self.issues)

    def issue_dicts(self, limit: int | None = None) -> list[dict]:
        """错误列表序列化；响应场景用 limit 截断防止超大响应"""

        issues = self.issues if limit is None else self.issues[:limit]
        return [issue.to_dict() for issue in issues]

    def summary(self, max_messages: int = 3) -> str:
        """取前几条错误消息拼成摘要，写导入日志用"""

        messages = [issue.message for issue in self.issues[:max_messages]]
        if len(self.issues) > max_messages:
            messages.append(f"…等共 {len(self.issues)} 条问题")
        return "；".join(messages) if messages else "无"
