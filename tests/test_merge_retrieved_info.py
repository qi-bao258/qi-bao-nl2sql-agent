"""
召回信息合并节点单元测试

覆盖元数据与向量索引不同步场景（按 id 回查返回 None）的防御行为：
节点应跳过失效 id 并留痕告警，而不是让 None 进上下文炸掉整条链路。
Meta MySQL 仓储用最小 Fake 替换，不发起真实网络请求。
运行：uv run pytest tests/test_merge_retrieved_info.py -v
"""

import asyncio

from app.agent.nodes.merge_retrieved_info import merge_retrieved_info
from app.entities.column_info import ColumnInfo
from app.entities.metric_info import MetricInfo
from app.entities.value_info import ValueInfo


class FakeRuntime:
    """最小 Runtime 替身：提供 stream_writer 与 Meta MySQL 仓储"""

    def __init__(self, repo):
        self.repo = repo
        self.events = []

    @property
    def stream_writer(self):
        def writer(event):
            self.events.append(event)

        return writer

    @property
    def context(self):
        return {"meta_mysql_repository": self.repo}


class FakeMetaRepo:
    """按 id 字典回查的元数据仓储替身；字典里没有的 id 返回 None

    批量方法与真实仓储语义一致：查不到的 id 不出现在返回字典里。
    记录调用次数，用于断言合并节点走的是批量回查而非逐条 N+1。
    """

    def __init__(self, columns: dict, tables: dict, key_columns: dict | None = None):
        self.columns = columns
        self.tables = tables
        self.key_columns = key_columns or {}
        self.batch_column_calls = 0
        self.batch_table_calls = 0

    async def get_column_info_by_id(self, id: str):
        return self.columns.get(id)

    async def get_column_infos_by_ids(self, ids: list[str]) -> dict:
        self.batch_column_calls += 1
        return {i: self.columns[i] for i in ids if i in self.columns}

    async def get_table_info_by_id(self, id: str):
        return self.tables.get(id)

    async def get_table_infos_by_ids(self, ids: list[str]) -> dict:
        self.batch_table_calls += 1
        return {i: self.tables[i] for i in ids if i in self.tables}

    async def get_key_columns_by_table_id(self, table_id: str):
        return self.key_columns.get(table_id, [])

    async def get_key_columns_by_table_ids(self, table_ids: list[str]) -> dict:
        grouped = {table_id: [] for table_id in table_ids}
        for table_id in table_ids:
            grouped[table_id] = self.key_columns.get(table_id, [])
        return grouped


def make_column(id: str, table_id: str = "t1", examples: list | None = None):
    return ColumnInfo(
        id=id,
        name=id.split(".")[-1],
        type="VARCHAR",
        role="dimension",
        examples=examples if examples is not None else [],
        description="测试字段",
        alias=[],
        table_id=table_id,
    )


def make_table(id: str):
    from app.entities.table_info import TableInfo

    return TableInfo(id=id, name=id, role="dim", description="测试表")


def run_merge(state: dict, repo: FakeMetaRepo):
    runtime = FakeRuntime(repo)
    return asyncio.run(merge_retrieved_info(state, runtime)), runtime  # type: ignore[arg-type]


# ===== 指标依赖字段补齐：失效 id 跳过 =====


def test_missing_metric_relevant_column_is_skipped():
    """指标依赖字段在元数据中不存在（回查 None）时应跳过，不抛 AttributeError"""

    col = make_column("dim_region.region_name")
    repo = FakeMetaRepo(
        columns={"dim_region.region_name": col},
        tables={"t1": make_table("t1")},
    )
    state = {
        "retrieved_column_infos": [col],
        "retrieved_metric_infos": [
            MetricInfo(
                id="m1",
                name="GMV",
                description="成交总额",
                # stale_column 已不在元数据里
                relevant_columns=["dim_region.region_name", "stale.column_id"],
                alias=[],
            )
        ],
        "retrieved_value_infos": [],
    }

    result, runtime = run_merge(state, repo)

    # 只剩有效字段进上下文，None 没有混进来
    assert len(result["table_infos"][0]["columns"]) == 1
    # 步骤正常 success，不再整链路报错
    statuses = [(e["step"], e["status"]) for e in runtime.events]
    assert ("合并召回信息", "success") in statuses


def test_missing_value_column_is_skipped():
    """字段取值召回命中的旧 column_id 已不在元数据中时，跳过该取值"""

    col = make_column("dim_region.region_name")
    repo = FakeMetaRepo(columns={"dim_region.region_name": col}, tables={"t1": make_table("t1")})
    state = {
        "retrieved_column_infos": [col],
        "retrieved_metric_infos": [],
        "retrieved_value_infos": [
            ValueInfo(id="v1", value="华北", column_id="stale.column_id")
        ],
    }

    result, runtime = run_merge(state, repo)

    # 跳过失效取值，链路不炸
    assert result["table_infos"][0]["columns"][0]["name"] == "region_name"


def test_valid_value_still_merged_into_examples():
    """有效取值仍正常合并进字段 examples（回归保护：防御不影响正常路径）"""

    col = make_column("dim_region.region_name")
    repo = FakeMetaRepo(columns={"dim_region.region_name": col}, tables={"t1": make_table("t1")})
    state = {
        "retrieved_column_infos": [],
        "retrieved_metric_infos": [],
        "retrieved_value_infos": [
            ValueInfo(id="v1", value="华北", column_id="dim_region.region_name"),
            ValueInfo(id="v2", value="华北", column_id="dim_region.region_name"),
        ],
    }

    result, _ = run_merge(state, repo)

    assert result["table_infos"][0]["columns"][0]["examples"] == ["华北"]


# ===== 表元数据回查：失效表 id 跳过 =====


def test_missing_table_is_skipped():
    """字段所属表已被删除/重建换 id 时跳过该表，其余候选表保留"""

    good_col = make_column("dim_region.region_name", table_id="t1")
    stale_col = make_column("ghost.legacy_col", table_id="t_gone")
    repo = FakeMetaRepo(
        columns={"dim_region.region_name": good_col, "ghost.legacy_col": stale_col},
        # t_gone 不在 tables 里 -> 回查返回 None
        tables={"t1": make_table("t1")},
    )
    state = {
        "retrieved_column_infos": [good_col, stale_col],
        "retrieved_metric_infos": [],
        "retrieved_value_infos": [],
    }

    result, runtime = run_merge(state, repo)

    # 只有 t1 进表上下文，失效表被跳过
    assert [t["name"] for t in result["table_infos"]] == ["t1"]
    statuses = [(e["step"], e["status"]) for e in runtime.events]
    assert ("合并召回信息", "success") in statuses


def test_key_columns_batched_and_appended():
    """主外键走批量补齐路径：Join 关键字段进上下文，表信息一次批量取回"""

    col = make_column("dim_region.region_name", table_id="t1")
    key_col = make_column("t1.pk_region_id", table_id="t1")
    repo = FakeMetaRepo(
        columns={"dim_region.region_name": col, "t1.pk_region_id": key_col},
        tables={"t1": make_table("t1")},
        key_columns={"t1": [key_col]},
    )
    state = {
        "retrieved_column_infos": [col],
        "retrieved_metric_infos": [],
        "retrieved_value_infos": [],
    }

    result, _ = run_merge(state, repo)

    names = [c["name"] for c in result["table_infos"][0]["columns"]]
    assert "region_name" in names
    assert "pk_region_id" in names
    # 表信息与主外键都走批量方法，避免 N+1
    assert repo.batch_table_calls == 1
