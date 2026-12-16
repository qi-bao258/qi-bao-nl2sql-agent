"""
表信息过滤节点

负责在合并后的候选表结构中筛选出当前问题真正需要的表和字段
这里让大模型只返回“保留哪些表和字段”的选择结果，真正的结构裁剪仍由程序完成
"""

import yaml
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import fast_llm as llm
from app.agent.metrics import matching_metrics, needs_order_bridge, requested_dimensions
from app.agent.state import DataAgentState, TableInfoState
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt

# 主外键字段不参与裁剪：多表 Join 的连接路径依赖它们，
# LLM 按“问题相关性”选择时通常不会想到 join 键，裁掉会直接断掉 join 路径
_KEY_ROLES = ("primary_key", "foreign_key")


async def filter_table(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """根据用户问题裁剪候选表结构上下文"""

    writer = runtime.stream_writer
    step = "过滤表信息"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        query = state["query"]
        table_infos: list[TableInfoState] = state["table_infos"]

        # table_infos 是嵌套结构，转成 YAML 后更适合放进提示词，也保留中文字段说明
        prompt = PromptTemplate(
            template=load_prompt("filter_table_info"),
            input_variables=["query", "table_infos"],
        )
        # filter_table_info prompt 要求模型只输出 JSON 对象：表名 -> 字段名列表
        output_parser = JsonOutputParser()
        # LCEL 管道：填充提示词 -> 调用模型 -> 解析 JSON
        chain = prompt | llm | output_parser

        result = await chain.ainvoke(
            {
                "query": query,
                "table_infos": yaml.dump(
                    table_infos, allow_unicode=True, sort_keys=False
                ),
            }
        )
        if not isinstance(result, dict) or not all(
            isinstance(cols, list) for cols in result.values()
        ):
            raise ValueError("表筛选结果需要映射到字段列表")
        # 模型只负责选择，程序根据选择结果从原始 TableInfoState 中裁剪，避免模型重写复杂结构出错
        # 主外键字段无条件保留，保证多表查询的 Join 路径不被裁断
        filtered_table_infos: list[TableInfoState] = []
        required = {col for m in matching_metrics(query) for col in m.relevant_columns}
        required.update(requested_dimensions(query))
        selected = set(result) | {key.split(".")[0] for key in required}
        if needs_order_bridge(selected):
            required.add("fact_order.order_id")
        for table_info in table_infos:
            name = table_info["name"]
            if name in result or any(col.startswith(name + ".") for col in required):
                columns = [
                    column_info
                    for column_info in table_info["columns"]
                    if column_info["name"] in result.get(name, [])
                    or f"{name}.{column_info['name']}" in required
                    or column_info.get("role") in _KEY_ROLES
                ]
                filtered_table_infos.append({**table_info, "columns": columns})

        logger.info(
            f"过滤后的表信息：{[filtered_table_info['name'] for filtered_table_info in filtered_table_infos]}"
        )
        writer({"type": "progress", "step": step, "status": "success"})
        return {"table_infos": filtered_table_infos}

    except Exception as e:
        # 过滤是优化步骤而非必需步骤：LLM 输出格式抖动/解析失败时降级为不过滤，
        # 保留全部候选表结构继续走生成，避免一次 JSON 解析失败拖垮整条链路
        logger.warning(f"{step} failed（已降级为不过滤）: {e}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"table_infos": state["table_infos"]}
