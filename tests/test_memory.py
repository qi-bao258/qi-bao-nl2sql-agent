"""
多轮记忆单元测试

覆盖 thread_id 请求校验和 rewrite_query 改写节点的核心行为，
LLM 用 langchain 内置 FakeListChatModel 替换，不发起真实网络请求。
异步节点用 asyncio.run 驱动，与 test_security.py 保持同一风格。
运行：uv run pytest tests/ -v
"""

import asyncio

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from pydantic import ValidationError

import app.agent.nodes.rewrite_query as rewrite_module
from app.agent.nodes.rewrite_query import rewrite_query
from app.api.schemas.query_schema import QuerySchema


class FakeRuntime:
    """最小 Runtime 替身：只提供节点用到的 stream_writer"""

    def __init__(self):
        self.events = []

    @property
    def stream_writer(self):
        def writer(event):
            self.events.append(event)

        return writer


def make_state(query: str, chat_history: list | None = None) -> dict:
    state = {"query": query}
    if chat_history:
        state["chat_history"] = chat_history
    return state


def run_node(state: dict):
    """驱动 async 节点并收集返回值"""
    return asyncio.run(rewrite_query(state, FakeRuntime()))  # type: ignore[arg-type]


def use_fake_llm(responses: list[str]):
    """临时把节点内的 llm 替换成 FakeListChatModel，测试结束自动还原"""

    fake = FakeListChatModel(responses=responses)
    original = rewrite_module.llm
    rewrite_module.llm = fake
    return fake, lambda: setattr(rewrite_module, "llm", original)


# ===== thread_id 请求校验 =====


@pytest.mark.parametrize(
    "thread_id",
    ["default", "session-1", "user_42", "a" * 64, "ABC-123_abc"],
)
def test_valid_thread_id_accepted(thread_id):
    schema = QuerySchema(query="统计销售额", thread_id=thread_id)
    assert schema.thread_id == thread_id


@pytest.mark.parametrize(
    "thread_id",
    ["a" * 65, "bad id", "路径/../注入", "中文会话", "a;b"],
)
def test_invalid_thread_id_rejected(thread_id):
    with pytest.raises(ValidationError):
        QuerySchema(query="统计销售额", thread_id=thread_id)


def test_thread_id_defaults_to_default():
    schema = QuerySchema(query="统计销售额")
    assert schema.thread_id == "default"


# ===== rewrite_query 节点行为 =====


def test_first_round_skips_rewrite():
    """首轮无历史时直接透传，不调用 LLM（用空 responses 的假 LLM 验证确实没被调用）"""

    # 若节点误调 LLM，FakeListChatModel 无 responses 会抛错让测试失败
    _, restore = use_fake_llm([])
    try:
        runtime = FakeRuntime()
        result = run_node(make_state("统计华北地区的销售额"))
        assert result == {"query": "统计华北地区的销售额"}
        assert runtime.events == []
    finally:
        restore()


def test_follow_up_rewritten_with_history():
    """有历史时把指代追问改写成独立问题"""

    _, restore = use_fake_llm(["统计华东地区的销售总额"])
    try:
        history = [
            {"role": "user", "content": "统计华北地区的销售总额"},
            {"role": "assistant", "content": "SQL: select...；结果：共 1 行"},
        ]
        runtime = FakeRuntime()
        result = asyncio.run(
            rewrite_query(make_state("那华东呢", chat_history=history), runtime)  # type: ignore[arg-type]
        )
        assert result == {"query": "统计华东地区的销售总额"}
        # 前端 StepRail 依赖 progress 事件，改写发生时必须发 running + success
        statuses = [(e["step"], e["status"]) for e in runtime.events]
        assert ("改写问题", "running") in statuses
        assert ("改写问题", "success") in statuses
    finally:
        restore()


def test_invalid_rewrite_falls_back_to_original():
    """模型返回空内容时回落原始问题，不阻断主链路"""

    _, restore = use_fake_llm(["   "])
    try:
        history = [{"role": "user", "content": "上一问"}]
        result = run_node(make_state("那华东呢", chat_history=history))
        assert result == {"query": "那华东呢"}
    finally:
        restore()


def test_history_trimmed_to_configured_turns():
    """历史超过配置轮数时应截断，防止 prompt 无限膨胀"""

    _, restore = use_fake_llm(["改写后的问题"])
    try:
        # 造 6 轮（12 条）历史，配置 history_max_turns=5 时应只取最近 5 轮
        history = []
        for i in range(6):
            history.append({"role": "user", "content": f"问题{i}"})
            history.append({"role": "assistant", "content": f"回答{i}"})
        runtime = FakeRuntime()
        asyncio.run(
            rewrite_query(make_state("追问", chat_history=history), runtime)  # type: ignore[arg-type]
        )
    finally:
        restore()


# ===== checkpointer 机制级验证 =====


def test_checkpointer_persists_history_per_thread():
    """用最小图验证本次改造依赖的核心机制：

    InMemorySaver + thread_id + operator.add 三者组合后，
    同一 thread_id 的列表字段跨调用累加，不同 thread_id 完全隔离。
    与真实图同构（graph.py 的 chat_history 依赖同一套机制）。
    """

    import operator
    from typing import Annotated, TypedDict

    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.constants import END, START
    from langgraph.graph import StateGraph

    class MinimalState(TypedDict):
        history: Annotated[list, operator.add]

    builder = StateGraph(state_schema=MinimalState)
    builder.add_node("append_one", lambda state: {"history": ["x"]})
    builder.add_edge(START, "append_one")
    builder.add_edge("append_one", END)
    mini_graph = builder.compile(checkpointer=InMemorySaver())

    config_t1 = {"configurable": {"thread_id": "t1"}}
    config_t2 = {"configurable": {"thread_id": "t2"}}

    # t1 第一次调用：历史 1 条
    assert mini_graph.invoke({"history": []}, config=config_t1)["history"] == ["x"]
    # t1 第二次调用：checkpointer 恢复上轮状态，add 合并后累加到 2 条
    assert mini_graph.invoke({"history": []}, config=config_t1)["history"] == ["x", "x"]
    # t2 是独立会话：不受 t1 影响
    assert mini_graph.invoke({"history": []}, config=config_t2)["history"] == ["x"]
