"""
元数据库 MySQL 仓储

这一层对应文档里的 Meta Repository，负责接收业务实体并落到 Meta MySQL
Repository 自身只关心“如何写入”，而“哪些写操作要放在同一笔事务里”，由 Service 层统一决定

表 字段 指标和字段指标关系都会先以业务实体流转，再在这里统一转成 ORM 模型
问数链路运行时也会从这里读取元数据，用来把召回到的 id 补齐成完整实体
"""

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities.column_info import ColumnInfo
from app.entities.column_metric import ColumnMetric
from app.entities.metric_info import MetricInfo
from app.entities.table_info import TableInfo
from app.models.column_info import ColumnInfoMySQL
from app.models.column_metric import ColumnMetricMySQL
from app.models.metric_info import MetricInfoMySQL
from app.models.table_info import TableInfoMySQL
from app.repositories.mysql.meta.mappers.column_info_mapper import ColumnInfoMapper
from app.repositories.mysql.meta.mappers.column_metric_mapper import ColumnMetricMapper
from app.repositories.mysql.meta.mappers.metric_info_mapper import MetricInfoMapper
from app.repositories.mysql.meta.mappers.table_info_mapper import TableInfoMapper


class MetaMySQLRepository:
    """负责把元数据业务实体持久化到 Meta MySQL"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def clear_all(self):
        """清空全部元数据表，供知识库全量重建使用

        元数据是 DW 的派生物，真相源在数仓，重建语义就是"清空后重写"，
        这样重复构建天然幂等（对应验收标准"重跑记录数不变"）。
        """

        for model in (
            ColumnMetricMySQL,
            ColumnInfoMySQL,
            MetricInfoMySQL,
            TableInfoMySQL,
        ):
            await self.session.execute(delete(model))
        # 独立事务立即提交，避免与 service 后续的 begin() 撞车
        await self.session.commit()

    def save_table_infos(self, table_infos: list[TableInfo]):
        """批量保存表元数据。输入仍然是业务实体，而不是 ORM 模型"""
        self.session.add_all(
            [TableInfoMapper.to_model(table_info) for table_info in table_infos]
        )

    def save_column_infos(self, column_infos: list[ColumnInfo]):
        """批量保存字段元数据。实体到模型的转换统一通过 Mapper 完成"""
        self.session.add_all(
            [ColumnInfoMapper.to_model(column_info) for column_info in column_infos]
        )

    def save_metric_infos(self, metric_infos: list[MetricInfo]):
        """批量保存指标元数据。指标本身和字段关联关系分开写入"""
        self.session.add_all(
            [MetricInfoMapper.to_model(metric_info) for metric_info in metric_infos]
        )

    def save_column_metrics(self, column_metrics: list[ColumnMetric]):
        """批量保存字段与指标的关联关系"""
        self.session.add_all(
            [
                ColumnMetricMapper.to_model(column_metric)
                for column_metric in column_metrics
            ]
        )

    async def get_column_info_by_id(self, id: str) -> ColumnInfo | None:
        """按字段 id 查询字段元数据，供召回信息合并阶段补齐字段上下文"""

        column_info: ColumnInfoMySQL | None = await self.session.get(
            ColumnInfoMySQL, id
        )
        if column_info:
            return ColumnInfoMapper.to_entity(column_info)
        else:
            return None

    async def get_column_infos_by_ids(self, ids: list[str]) -> dict[str, ColumnInfo]:
        """按 id 批量查询字段元数据，替代循环逐条回查（消除 N+1 次独立 SQL）

        返回以字段 id 为 key 的字典；查不到的 id 不在字典中，
        调用方按"缺失即失效"的语义处理，与 get_column_info_by_id 返回 None 一致。
        """

        if not ids:
            return {}
        stmt = select(ColumnInfoMySQL).where(ColumnInfoMySQL.id.in_(ids))
        result = await self.session.scalars(stmt)
        # JSON 列（examples/alias）只有带上 ORM 列类型信息才会被反序列化成 list
        return {
            model.id: ColumnInfoMapper.to_entity(model) for model in result.all()
        }

    async def get_table_infos_by_ids(self, ids: list[str]) -> dict[str, TableInfo]:
        """按 id 批量查询表元数据，供合并阶段一次性取回全部候选表"""

        if not ids:
            return {}
        stmt = select(TableInfoMySQL).where(TableInfoMySQL.id.in_(ids))
        result = await self.session.scalars(stmt)
        return {
            model.id: TableInfoMapper.to_entity(model) for model in result.all()
        }

    async def get_table_info_by_id(self, id: str) -> TableInfo | None:
        """按表 id 查询表元数据，最终组装成提示词里的表结构信息"""

        table_info: TableInfoMySQL | None = await self.session.get(TableInfoMySQL, id)
        if table_info:
            return TableInfoMapper.to_entity(table_info)
        else:
            return None

    async def get_key_columns_by_table_id(self, table_id: str) -> list[ColumnInfo]:
        """查询指定表的主外键字段，避免 Join 关键字段被向量召回漏掉"""

        # 主外键字段用于后续生成 join 条件，不能完全依赖向量召回命中
        # 这里走 ORM 查询而不是裸 SQL：column_info 的 examples / alias 是 JSON 列，
        # 只有带上 ORM 列类型信息，SQLAlchemy 才会把 JSON 字符串反序列化成 list，
        # 和 get_column_info_by_id() 保持一致的返回值形态
        stmt = select(ColumnInfoMySQL).where(
            ColumnInfoMySQL.table_id == table_id,
            ColumnInfoMySQL.role.in_(("primary_key", "foreign_key")),
        )
        result = await self.session.scalars(stmt)
        return [ColumnInfoMapper.to_entity(model) for model in result.all()]

    async def get_key_columns_by_table_ids(
        self, table_ids: list[str]
    ) -> dict[str, list[ColumnInfo]]:
        """批量查询多张表的主外键字段，一次 IN 查询替代逐表循环

        注意：AsyncSession 不允许同一 session 并发执行查询，因此多表场景
        不能用 gather 并发调用 get_key_columns_by_table_id，必须合并为单条 SQL。
        返回以 table_id 为 key 的字典；没有主外键的表对应空列表。
        """

        if not table_ids:
            return {}
        stmt = select(ColumnInfoMySQL).where(
            ColumnInfoMySQL.table_id.in_(table_ids),
            ColumnInfoMySQL.role.in_(("primary_key", "foreign_key")),
        )
        result = await self.session.scalars(stmt)
        grouped: dict[str, list[ColumnInfo]] = {
            table_id: [] for table_id in table_ids
        }
        for model in result.all():
            entity = ColumnInfoMapper.to_entity(model)
            grouped[entity.table_id].append(entity)
        return grouped
