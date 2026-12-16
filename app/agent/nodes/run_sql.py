"""
SQL 执行节点

负责执行最终 SQL，并记录查询结果。
它是当前 SQL 闭环的结束节点，执行完成后流程进入 END。

生产化改造：
- 结果日志只记录行数与摘要，避免大结果集刷爆日志
- 执行异常不向外暴露原始报错，交给 service 层统一脱敏
- 成功问答写入 chat_history，由 checkpointer 按 thread_id 跨轮持久化
"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.conf.app_config import app_config
from app.core.log import logger


async def run_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """执行 SQL 并产出最终问数结果"""

    writer = runtime.stream_writer
    step = "执行SQL"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        # 这里拿到的可能是 generate_sql 直接通过校验的 SQL，也可能是 correct_sql 覆盖后的 SQL
        sql = state["sql"]
        dw_mysql_repository = runtime.context["dw_mysql_repository"]

        # 真实数据库访问统一封装在仓储层，节点只负责从状态取 SQL 并触发执行
        # 仓储层内部已包含只读白名单校验、执行超时和行数上限保护
        result = await dw_mysql_repository.run(sql)

        # 只记录行数与首行摘要：大结果集全量打日志会拖慢 IO 并加速日志膨胀
        preview = str(result[0])[:200] if result else "无数据"
        logger.info(f"SQL执行完成：{len(result)} 行，首行摘要：{preview}")
        writer({"type": "progress", "step": step, "status": "success"})
        # 把实际执行的 SQL 随结果事件下发：前端「查看SQL」直接展示这条语句，
        # 免去用户翻后端日志的麻烦；correct_sql 修正过的场景尤其重要
        writer(
            {
                "type": "result",
                "data": result,
                "sql": sql,
                "atLimit": len(result) >= app_config.sql.max_rows,
            }
        )

        # 成功的问答写入对话历史，由 checkpointer 按 thread_id 持久化，
        # 供下一轮追问改写使用；assistant 内容只存 SQL 和结果摘要，
        # 避免大结果集被带进历史反复进入后续 prompt
        summary = f"共 {len(result)} 行；首行：{preview}"
        chat_history = [
            {"role": "user", "content": state["query"]},
            {"role": "assistant", "content": f"SQL: {sql}；结果：{summary}"},
        ]
        # query_result 写回状态供下游结果解释节点消费
        return {"chat_history": chat_history, "query_result": result}

    except Exception as e:
        # 完整异常进日志（含堆栈），SSE 侧由 query_service 统一脱敏后再发给前端
        # 失败轮不写入 chat_history，避免污染下一轮的追问改写上下文
        logger.exception(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
