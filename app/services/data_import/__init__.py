"""
数据导入流水线（业务系统人工导出文件 -> 电商数仓）

模块职责划分（后续横向扩展新表时只动 spec 文件 + registry 注册，其余复用）：
- errors.py   导入问题与结果的数据结构（行号级错误定位）
- parser.py   文件字节 -> ParsedFile（CSV/XLSX，编码与分隔符自动识别）
- spec.py     TableImportSpec 抽象：字段规格、别名映射、类型校验、一致性检查声明
- order_spec.py  fact_order 的具体导入规格（唯一需要为业务表定制的部分）
- registry.py 目标表注册表：路由层按 target key 取规格
- service.py  编排：解析 -> 映射 -> 校验 -> 一致性检查 -> 事务导入 -> 导入日志

严格全有或全无策略：任何一行解析/校验/一致性检查失败，整批拒绝且不写库。
"""

from app.services.data_import.registry import get_spec, list_targets
from app.services.data_import.service import data_import_service

__all__ = ["data_import_service", "get_spec", "list_targets"]
