"""
失败兜底节点

当 SQL 修正次数达到上限仍然校验失败时，图会路由到这里终止流程。
与节点内部直接 raise 不同，这里主动产出一条结构化 error SSE 事件，
让前端拿到可读的失败原因和已尝试次数，而不是一条裸异常堆栈。

脱敏策略：
- 对外只暴露错误的安全分类摘要，不透出原始数据库报错
  （原始报错可能包含表名、字段名等内部结构信息）
- 完整报错只进日志侧，配合 request_id 排查
"""

import re

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger

# 校验失败报错的安全分类规则：按出现的关键特征归到用户可理解的失败原因
_ERROR_CLASSIFICATIONS: list[tuple[str, str]] = [
    (r"大区名称|重复统计|修正后丢失|跨年或未限定", "统计口径或筛选条件未通过校验"),
    (r"timeout|timed?\s?out", "查询超时"),
    (r"syntax|1064|parse", "生成的查询存在语法问题"),
    (r"unknown column", "引用了当前数据中不存在的字段"),
    (r"unknown table|doesn't exist|does not exist|no such table", "引用了当前数据中不存在的表"),
    (r"denied|permission|access", "数据访问权限不足"),
    (r"connection|connect", "数据连接异常"),
]


def classify_error(error: str) -> str:
    """把原始校验报错归到安全摘要分类，未命中时给通用话术"""

    lowered = error.lower()
    for pattern, label in _ERROR_CLASSIFICATIONS:
        if re.search(pattern, lowered):
            return label
    return "生成结果未通过数据校验"


async def handle_failure(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """终止流程并向前端返回结构化失败原因"""

    writer = runtime.stream_writer
    query = state.get("query", "")

    # 空召回门禁场景：知识库里没有任何相关表，给出引导性话术
    # （区别于 SQL 校验失败，此时问题还没走到生成阶段）
    # 注意判定条件是"键存在且为空"：SQL 修正失败路径的 state 必然带 table_infos，
    # 缺键的异常场景仍走通用兜底话术
    if "table_infos" in state and not state["table_infos"]:
        message = (
            "未能从知识库中找到与问题相关的数据表，可能问法过于宽泛、"
            "超出了当前知识库覆盖的业务范围，或知识库尚未构建。"
            "请尝试换一种更具体的问法（指明指标或业务对象），或先执行元数据知识库构建。"
        )
        writer({"type": "error", "message": message})
        logger.warning(f"空召回门禁触发：query={query}")
        return {}

    error = state.get("error") or "未知错误"
    correct_count = state.get("correct_count", 0)

    # 对外只给安全分类摘要；原始报错（可能含表名字段名）只留在日志
    reason = classify_error(error)
    message = (
        f"抱歉，这个问题尝试 {correct_count} 次修正后仍无法生成可执行的查询"
        f"（原因：{reason}）。请尝试换一种问法，或缩小问题范围。"
    )

    writer({"type": "error", "message": message})
    logger.error(
        f"问数失败兜底：query={query} | 重试 {correct_count} 次 | 分类={reason} | 最后错误={error}"
    )
    # 兜底节点不改变业务状态，返回空更新即可，图在此走向 END
    return {}
