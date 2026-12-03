"""
P1 修复的节点级单元测试

覆盖：结果解释节点、失败兜底脱敏、表过滤保留主外键与降级、
关键词截断保序去重。LLM 用替身替换，仓储用 Fake 替换。
异步节点统一用 asyncio.run 驱动，与 test_memory.py 保持同一风格。
运行：uv run pytest tests/test_agent_p1_fixes.py -v
"""

import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel

import app.agent.nodes.explain_result as explain_module
import app.agent.nodes.extract_keywords as keywords_module
import app.agent.nodes.filter_table as filter_table_module
from app.agent.nodes.explain_result import explain_result
from app.agent.nodes.extract_keywords import MAX_KEYWORDS, extract_keywords
from app.agent.nodes.filter_table import filter_table
from app.agent.nodes.handle_failure import classify_error, handle_failure


class FakeRuntime:
    """最小 Runtime 替身：只提供节点用到的 stream_writer"""

    def __init__(self):
        self.events = []

    @property
    def stream_writer(self):
        def writer(event):
            self.events.append(event)

        return writer


class RecordingFakeChatModel(FakeListChatModel):
    """记录收到的 prompt 的假模型，用于断言喂给 LLM 的内容"""

    prompts: list = []

    def _call(self, messages, stop=None, run_manager=None, **kwargs):
        # 基类约定 _call 返回纯字符串，由基类包装成 AIMessage
        self.prompts.append(str(messages[0].content))
        return self.responses[0]


def use_fake_llm(module, responses: list[str]):
    """临时把指定节点模块内的 llm 替换成假模型，返回 (模型, 还原函数)"""

    fake = RecordingFakeChatModel(responses=responses)
    original = module.llm
    module.llm = fake
    return fake, lambda: setattr(module, "llm", original)


def run_node(node, state):
    return asyncio.run(node(state, FakeRuntime()))  # type: ignore[arg-type]


# ===== 结果解释节点 =====


def test_explain_result_emits_summary():
    """有结果时调用 LLM 生成解读，并通过 summary 事件输出"""

    _, restore = use_fake_llm(explain_module, ["华东地区 GMV 最高，总额 328 万元。"])
    try:
        runtime = FakeRuntime()
        state = {"query": "哪个大区GMV最高", "query_result": [{"region": "华东", "gmv": 3280000}]}
        result = asyncio.run(explain_result(state, runtime))  # type: ignore[arg-type]

        assert result == {}
        types = [(e["type"], e.get("status", e.get("text"))) for e in runtime.events]
        assert ("summary", "华东地区 GMV 最高，总额 328 万元。") in types
        assert ("progress", "success") in types
    finally:
        restore()


def test_explain_result_truncates_rows_to_configured_limit():
    """超过 explain_max_rows 的结果只取前 N 行喂给 LLM"""

    fake, restore = use_fake_llm(explain_module, ["结论"])
    try:
        big_result = [{"i": i} for i in range(100)]
        state = {"query": "q", "query_result": big_result}
        run_node(explain_result, state)

        sent_prompt = fake.prompts[-1]
        assert '"i": 9' in sent_prompt
        assert '"i": 10' not in sent_prompt
    finally:
        restore()


def test_explain_result_empty_result_skips_llm():
    """空结果不调 LLM，直接给固定话术"""

    _, restore = use_fake_llm(explain_module, [])  # 若误调 LLM 会抛错使测试失败
    try:
        runtime = FakeRuntime()
        state = {"query": "q", "query_result": []}
        asyncio.run(explain_result(state, runtime))  # type: ignore[arg-type]

        texts = [e.get("text") for e in runtime.events if e["type"] == "summary"]
        assert texts == ["查询结果为空，当前筛选条件下没有匹配的数据。"]
    finally:
        restore()


def test_explain_result_llm_failure_degrades_gracefully():
    """LLM 异常时降级跳过解读：不抛异常、链路正常收尾、不发 summary"""

    # 空 responses 的假模型被调用时会抛错，模拟 LLM 故障
    _, restore = use_fake_llm(explain_module, [])
    try:
        runtime = FakeRuntime()
        state = {"query": "q", "query_result": [{"a": 1}]}
        result = asyncio.run(explain_result(state, runtime))  # type: ignore[arg-type]

        assert result == {}
        assert all(e["type"] != "summary" for e in runtime.events)
        # 步骤以 success 收尾（降级不算失败），前端不会显示错误
        assert ("progress", "success") in [(e["type"], e.get("status")) for e in runtime.events]
    finally:
        restore()


# ===== 失败兜底脱敏 =====


def test_classify_error_maps_to_safe_labels():
    cases = [
        ("You have an error in your SQL syntax near 'FORM'", "生成的查询存在语法问题"),
        ("Query execution was interrupted: timeout", "查询超时"),
        ("Unknown column 'gmv_amount' in 'field list'", "引用了当前数据中不存在的字段"),
        ("Table 'dw.fact_order' doesn't exist", "引用了当前数据中不存在的表"),
        ("Access denied for user 'ro'", "数据访问权限不足"),
        ("some other weird error", "生成结果未通过数据校验"),
    ]
    for raw_error, expected in cases:
        assert classify_error(raw_error) == expected


def test_handle_failure_does_not_leak_raw_error():
    """对外消息只含安全分类，不包含表名/字段名等原始报错细节"""

    runtime = FakeRuntime()
    state = {
        "query": "q",
        "error": "Table 'dw.internal_secret_table' doesn't exist",
        "correct_count": 2,
    }
    asyncio.run(handle_failure(state, runtime))  # type: ignore[arg-type]

    errors = [e for e in runtime.events if e["type"] == "error"]
    assert len(errors) == 1
    message = errors[0]["message"]
    assert "internal_secret_table" not in message
    assert "引用了当前数据中不存在的表" in message


# ===== 表过滤：主外键保留 + 异常降级 =====


def make_table_state(name: str, columns: list[dict]) -> dict:
    return {"name": name, "role": "dim", "description": "", "columns": columns}


class FakeFilteredChain:
    """模拟 LLM 输出可控结果的过滤链"""

    def __init__(self, selection):
        self.selection = selection

    async def ainvoke(self, inputs):
        return self.selection

    def __or__(self, other):
        # prompt | llm | parser 从左到右构造，链对象要支持继续拼接
        return self


class ExplodingChain:
    """模拟 LLM 调用/解析失败的过滤链"""

    async def ainvoke(self, inputs):
        raise ValueError("json parse error")

    def __or__(self, other):
        return self


class FakePrompt:
    """替代 PromptTemplate：__or__ 直接返回预置的链"""

    def __init__(self, chain):
        self.chain = chain

    def __or__(self, other):
        return self.chain


def patch_filter_chain(monkeypatch, chain):
    """把 filter_table 模块内的 prompt|llm|parser 链整体替换"""

    original = filter_table_module.PromptTemplate
    monkeypatch.setattr(
        filter_table_module, "PromptTemplate", lambda **kwargs: FakePrompt(chain)
    )
    return lambda: monkeypatch.setattr(filter_table_module, "PromptTemplate", original)


def test_filter_table_keeps_key_columns(monkeypatch):
    """LLM 未选择主外键时，主外键仍被强制保留，join 路径不断裂"""

    restore = patch_filter_chain(
        monkeypatch, FakeFilteredChain({"dim_region": ["region_name"]})
    )
    try:
        state = {
            "query": "华东销售额",
            "table_infos": [
                make_table_state(
                    "dim_region",
                    [
                        {"name": "region_id", "type": "INT", "role": "primary_key", "examples": [], "description": "", "alias": []},
                        {"name": "region_name", "type": "VARCHAR", "role": "dimension", "examples": [], "description": "", "alias": []},
                        {"name": "order_id", "type": "INT", "role": "foreign_key", "examples": [], "description": "", "alias": []},
                        {"name": "manager", "type": "VARCHAR", "role": "dimension", "examples": [], "description": "", "alias": []},
                    ],
                )
            ],
        }
        result = asyncio.run(filter_table(state, FakeRuntime()))  # type: ignore[arg-type]

        kept = [c["name"] for c in result["table_infos"][0]["columns"]]
        # LLM 选中的在，主外键也在，未选中的普通字段被裁掉
        assert kept == ["region_id", "region_name", "order_id"]
    finally:
        restore()


def test_filter_table_degrades_on_parse_failure(monkeypatch):
    """LLM 输出/解析失败时降级为不过滤：保留全部候选，不抛异常"""

    restore = patch_filter_chain(monkeypatch, ExplodingChain())
    try:
        tables = [make_table_state("t1", [{"name": "c1", "role": "dimension"}])]
        state = {"query": "q", "table_infos": tables}
        result = asyncio.run(filter_table(state, FakeRuntime()))  # type: ignore[arg-type]

        # 降级返回原始候选，不抛异常
        assert result["table_infos"] == tables
    finally:
        restore()


# ===== 关键词截断 =====


def test_extract_keywords_truncates_and_keeps_order(monkeypatch):
    """关键词截断到上限、完整问题始终排最前、保序去重"""

    monkeypatch.setattr(
        keywords_module.jieba.analyse,
        "extract_tags",
        lambda *args, **kwargs: ["k1", "k2", "k3", "k4", "k5", "k6", "k7", "k8", "k9", "k10"],
    )
    result = run_node(extract_keywords, {"query": "完整问题"})

    keywords = result["keywords"]
    assert len(keywords) == MAX_KEYWORDS
    assert keywords[0] == "完整问题"
    # 截断保留的是权重最高的前 7 个 TF-IDF 关键词
    assert keywords[1:] == ["k1", "k2", "k3", "k4", "k5", "k6", "k7"]


def test_extract_keywords_dedupes_query_and_keywords(monkeypatch):
    """关键词与完整问题重复时不重复出现"""

    monkeypatch.setattr(
        keywords_module.jieba.analyse,
        "extract_tags",
        lambda *args, **kwargs: ["完整问题", "k1"],
    )
    result = run_node(extract_keywords, {"query": "完整问题"})
    assert result["keywords"] == ["完整问题", "k1"]
