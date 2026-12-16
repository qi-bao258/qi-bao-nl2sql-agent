"""
元数据知识构建配置

定义 meta_config.yaml 在程序中的结构，这份配置不描述底层基础设施
而是描述一次元数据知识构建要处理哪些表 哪些字段 和哪些指标，脚本入口会先读取 YAML
再把内容转换成这里定义的 dataclass 对象，后续服务层就可以按统一结构完成元数据同步
"""

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

from omegaconf import OmegaConf


@dataclass
class ColumnConfig:
    """
    单个字段的同步配置
    描述字段的业务角色 说明 别名以及是否同步字段值
    """

    name: str
    role: str
    description: str
    alias: list[str]
    sync: bool


@dataclass
class TableConfig:
    """
    单张表及其字段列表的同步配置
    一张表下面会继续声明需要纳入知识库的字段列表
    """

    name: str
    role: str
    description: str
    columns: list[ColumnConfig]


@dataclass
class MetricConfig:
    """
    单个指标的同步配置
    用来描述指标和底层字段之间的关联关系、标准计算公式与默认过滤条件
    """

    name: str
    description: str
    relevant_columns: list[str]
    alias: list[str]
    sql_expr: str = ""
    default_filters: list[str] = field(default_factory=list)


@dataclass
class RelationConfig:
    """
    表间关联关系与基数配置
    用于显式声明 Join 路径及一对多防膨胀约束
    """

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    cardinality: str = "N:1"
    note: str = ""


@dataclass
class MetaConfig:
    """
    元数据知识构建总配置
    tables 和 metrics 都允许为空 便于分阶段只构建其中一部分
    """

    tables: Optional[list[TableConfig]] = None
    metrics: Optional[list[MetricConfig]] = None
    relations: Optional[list[RelationConfig]] = None


_DEFAULT_META_CONFIG_PATH = (
    Path(__file__).resolve().parent.parent.parent / "conf" / "meta_config.yaml"
)


@lru_cache(maxsize=1)
def load_meta_config(config_path: str | None = None) -> MetaConfig:
    """加载并缓存结构化语义配置（用于补齐公式、默认过滤与表关联关系）"""

    path = Path(config_path) if config_path else _DEFAULT_META_CONFIG_PATH
    if not path.exists():
        return MetaConfig()
    schema = OmegaConf.structured(MetaConfig)
    raw = OmegaConf.load(path)
    merged = OmegaConf.merge(schema, raw)
    return OmegaConf.to_object(merged)
