"""
导入目标表注册表

新增目标表的标准动作（全项目唯一需要改动的注册点）：
1. 新建 xxx_spec.py 定义 TableImportSpec
2. 在 _SPECS 中登记 target key -> 规格
"""

from app.services.data_import.order_spec import get_fact_order_spec
from app.services.data_import.spec import TableImportSpec

# target key 与数仓表名保持一致，前端与 API 路径都用同一个 key
_SPECS: dict[str, TableImportSpec] = {}


def _register(spec: TableImportSpec) -> None:
    _SPECS[spec.key] = spec


_register(get_fact_order_spec())


def get_spec(target: str) -> TableImportSpec | None:
    """按 target key 取规格；未注册的目标返回 None（路由层转 404）"""

    return _SPECS.get(target)


def list_targets() -> list[dict]:
    """已注册的导入目标清单（供接口探测与前端下拉）"""

    return [
        {
            "key": spec.key,
            "display_name": spec.display_name,
            "pk_column": spec.pk_column,
            "insert_hint": spec.insert_hint,
        }
        for spec in _SPECS.values()
    ]
