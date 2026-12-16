"""
召回信息合并节点

负责把字段 字段取值和指标三路召回结果聚合成统一上下文
这一层会补齐指标依赖字段 字段真实取值 主外键字段和表信息
后续过滤节点不再关心信息来自哪个检索分支，只处理合并后的表上下文和指标上下文

生产化改造：
- 元数据回查批量化：指标依赖字段、取值所属字段合并成一次 IN 查询，
  表信息与主外键同样批量取回，替代循环逐条回查的 N+1 次独立 SQL
- 注意 AsyncSession 不允许并发查询，所有多表场景都合并为单条 SQL
"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.metrics import needs_order_bridge, requested_dimensions
from app.agent.state import (
    ColumnInfoState,
    DataAgentState,
    MetricInfoState,
    TableInfoState,
)
from app.conf.meta_config import load_meta_config
from app.core.log import logger
from app.entities.column_info import ColumnInfo
from app.entities.metric_info import MetricInfo
from app.entities.value_info import ValueInfo


async def merge_retrieved_info(
    state: DataAgentState, runtime: Runtime[DataAgentContext]
):
    """合并召回结果，并输出 SQL 生成前的候选表信息和指标信息"""

    writer = runtime.stream_writer
    step = "合并召回信息"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        retrieved_column_infos: list[ColumnInfo] = state["retrieved_column_infos"]
        retrieved_metric_infos: list[MetricInfo] = state["retrieved_metric_infos"]
        retrieved_value_infos: list[ValueInfo] = state["retrieved_value_infos"]

        meta_mysql_repository = runtime.context["meta_mysql_repository"]

        # 合并策略：
        # 字段召回 + 指标依赖字段 + 字段真实取值 + 主外键补齐
        # -> table_infos / metric_infos，交给后续过滤和 SQL 生成节点继续使用。

        # 1. 以 column_id 为 key 合并字段信息
        # 三路召回可能命中同一个字段，用 dict 可以自然去重；
        # 后续指标依赖字段和字段取值也都通过 column_id 合并进来。
        retrieved_column_infos_map: dict[str, ColumnInfo] = {
            retrieved_column_info.id: retrieved_column_info
            for retrieved_column_info in retrieved_column_infos
        }

        # 2. 收集缺失字段 id 并批量回查（一次 IN 查询替代循环逐条 get）
        # 指标告诉模型“怎么算”，但生成 SQL 还需要知道指标依赖哪些真实字段；
        # 字段取值召回命中的 column_id 也可能不在上下文里，同样需要补齐。
        missing_column_ids: set[str] = set()
        for retrieved_metric_info in retrieved_metric_infos:
            for relevant_column in retrieved_metric_info.relevant_columns:
                if relevant_column not in retrieved_column_infos_map:
                    missing_column_ids.add(relevant_column)
        for retrieved_value_info in retrieved_value_infos:
            if retrieved_value_info.column_id not in retrieved_column_infos_map:
                missing_column_ids.add(retrieved_value_info.column_id)

        dimensions = requested_dimensions(state.get("query", ""))
        candidate_tables = {key.split(".")[0] for key in set(retrieved_column_infos_map) | missing_column_ids | dimensions}
        if needs_order_bridge(candidate_tables):
            dimensions.add("fact_order.order_id")
        missing_column_ids.update(dimensions - retrieved_column_infos_map.keys())
        batch_columns: dict[str, ColumnInfo] = (
            await meta_mysql_repository.get_column_infos_by_ids(
                list(missing_column_ids)
            )
            if missing_column_ids
            else {}
        )

        for key in sorted(dimensions):
            if key in batch_columns:
                retrieved_column_infos_map[key] = batch_columns[key]

        # 3. 补齐指标依赖字段（保留原语义：缺失 id 跳过并留痕，不让 None 进上下文）
        for retrieved_metric_info in retrieved_metric_infos:
            for relevant_column in retrieved_metric_info.relevant_columns:
                if relevant_column in retrieved_column_infos_map:
                    continue
                column_info = batch_columns.get(relevant_column)
                if column_info is None:
                    # 元数据与向量索引不同步（元数据重建后旧 id 漂移）：跳过该字段
                    logger.warning(
                        f"指标依赖字段在元数据中不存在，已跳过: {relevant_column}"
                    )
                    continue
                retrieved_column_infos_map[relevant_column] = column_info

        # 4. 把字段取值合并回字段 examples
        # 字段取值召回命中的是 column_id + value，例如 dim_region.region_name.华北。
        # 把真实 value 放进字段 examples，可以帮助模型写出更接近真实数据的 where 条件。
        for retrieved_value_info in retrieved_value_infos:
            value = retrieved_value_info.value
            column_id = retrieved_value_info.column_id
            if column_id not in retrieved_column_infos_map:
                column_info = batch_columns.get(column_id)
                if column_info is None:
                    # 字段取值召回命中的旧 id 已不在元数据里，跳过该取值
                    logger.warning(
                        f"字段取值所属字段在元数据中不存在，已跳过: {column_id}"
                    )
                    continue
                retrieved_column_infos_map[column_id] = column_info
            if value not in retrieved_column_infos_map[column_id].examples:
                retrieved_column_infos_map[column_id].examples.append(value)

        # 5. 按表组织字段上下文
        # SQL 生成提示词通常按“表 -> 字段列表”的方式描述结构，
        # 所以这里先把分散的字段按 table_id 归到各自所属表下面。
        table_to_columns_map: dict[str, list[ColumnInfo]] = {}
        for column_info in retrieved_column_infos_map.values():
            table_id = column_info.table_id
            if table_id not in table_to_columns_map:
                table_to_columns_map[table_id] = []
            table_to_columns_map[table_id].append(column_info)

        # 6. 补齐主外键字段（多表合并为一次 IN 查询）
        # 主外键通常不会出现在用户问题里，单靠向量召回容易漏掉；
        # 但多表查询的 Join 路径必须依赖它们，所以每张候选表都要兜底补齐。
        # 注意：同一 AsyncSession 不允许并发查询，多表必须合并成单条 SQL 而非 gather
        table_ids = list(table_to_columns_map.keys())
        key_columns_by_table = await meta_mysql_repository.get_key_columns_by_table_ids(
            table_ids
        )
        for table_id in table_ids:
            column_ids = [
                column_info.id for column_info in table_to_columns_map[table_id]
            ]
            for key_column in key_columns_by_table.get(table_id, []):
                if key_column.id not in column_ids:
                    table_to_columns_map[table_id].append(key_column)

        # 7. 生成表结构上下文（表信息批量取回，一次 IN 查询）
        # 数据库实体里可能包含入库和索引用字段，传给模型前只保留必要信息，
        # 让后续过滤和 SQL 生成节点面对的是更稳定的 TableInfoState 结构。
        batch_tables = await meta_mysql_repository.get_table_infos_by_ids(table_ids)
        table_infos: list[TableInfoState] = []
        for table_id, column_infos in table_to_columns_map.items():
            table_info = batch_tables.get(table_id)
            if table_info is None:
                # 字段所属表已被删除/重建换 id：跳过该表，保留其余候选
                logger.warning(f"字段所属表在元数据中不存在，已跳过: {table_id}")
                continue
            columns = [
                ColumnInfoState(
                    name=column_info.name,
                    type=column_info.type,
                    role=column_info.role,
                    examples=column_info.examples,
                    description=column_info.description,
                    alias=column_info.alias,
                )
                for column_info in column_infos
            ]
            table_info_state = TableInfoState(
                name=table_info.name,
                role=table_info.role,
                description=table_info.description,
                columns=columns,
            )
            table_infos.append(table_info_state)

        # 8. 生成指标上下文
        # 指标上下文保留名称 描述 别名、依赖字段，并从结构化语义配置补齐标准公式与默认过滤条件。
        meta_cfg = load_meta_config()
        metric_cfg_map = {
            m.name: m for m in (meta_cfg.metrics or [])
        }
        metric_infos: list[MetricInfoState] = []
        for retrieved_metric_info in retrieved_metric_infos:
            cfg_metric = metric_cfg_map.get(retrieved_metric_info.name)
            sql_expr = (
                getattr(retrieved_metric_info, "sql_expr", "")
                or (cfg_metric.sql_expr if cfg_metric else "")
            )
            default_filters = (
                getattr(retrieved_metric_info, "default_filters", None)
                or (cfg_metric.default_filters if cfg_metric else [])
            )
            metric_state = MetricInfoState(
                name=retrieved_metric_info.name,
                description=retrieved_metric_info.description,
                relevant_columns=retrieved_metric_info.relevant_columns,
                alias=retrieved_metric_info.alias,
            )
            if sql_expr:
                metric_state["sql_expr"] = sql_expr
            if default_filters:
                metric_state["default_filters"] = list(default_filters)
            metric_infos.append(metric_state)

        logger.info(
            f"合并后的表信息：{[table_info['name'] for table_info in table_infos]}"
        )
        logger.info(
            f"合并后的指标信息：{[metric_info['name'] for metric_info in metric_infos]}"
        )

        writer({"type": "progress", "step": step, "status": "success"})
        return {
            "table_infos": table_infos,
            "metric_infos": metric_infos,
        }
    except Exception as e:
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
