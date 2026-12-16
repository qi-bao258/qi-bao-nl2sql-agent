"""
数仓 MySQL 仓储

这一层对应文档里的 DW Repository，职责是到真实数仓中补齐配置文件里
没有显式维护的信息，例如字段类型和字段示例值。Service 层只关心
“需要哪些信息”，具体怎样查数仓由仓储层统一封装
SQL 生成闭环中的数据库环境读取 SQL 校验和最终查询执行也集中放在这里

生产化改造：
- run 和 validate 前置 sql_guard 白名单校验，仓储层作为最后一道防线
- run 增加执行超时和最大返回行数，防止大结果集拖垮服务和前端
"""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.conf.app_config import app_config
from app.core.log import logger
from app.core.sql_guard import SQLGuardError, check_explain_plan, guard_select_sql


class DWMySQLRepository:
    """负责查询数仓真实表结构和字段样例值"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_column_types(self, table_name: str) -> dict[str, str]:
        """查询整张表的字段类型，作为 ColumnInfo.type 的真实来源"""
        sql = f"show columns from {table_name}"
        result = await self.session.execute(text(sql))
        result_dict = result.mappings().fetchall()
        return {row["Field"]: row["Type"] for row in result_dict}

    async def get_column_values(
        self, table_name: str, column_name: str, limit: int = 10
    ) -> list:
        """抽样查询字段示例值，供元数据入库和后续检索链路复用"""
        sql = f"select distinct {column_name} from {table_name} limit {limit}"
        result = await self.session.execute(text(sql))
        return [row[0] for row in result.fetchall()]

    async def get_db_info(self):
        """读取当前数仓数据库的方言和版本，供 SQL 生成提示词使用"""

        sql = "select version()"
        result = await self.session.execute(text(sql))
        version = result.scalar()

        # dialect 来自 SQLAlchemy 当前绑定的数据库方言，例如 mysql
        dialect = self.session.bind.dialect.name
        return {"dialect": dialect, "version": version}

    async def validate(self, sql: str):
        """用 EXPLAIN 让数据库提前解析 SQL，发现语法 表名 字段名等错误

        explain 语句无法参数化，因此拼接前必须先过 sql_guard 白名单，
        否则注入的 SQL 片段会被拼进 explain 直接送到数据库。
        """

        # guard 失败抛 SQLGuardError，由 validate_sql 节点捕获后写入 state["error"]
        guard_select_sql(sql)
        explain_sql = f"explain {sql}"
        result = await asyncio.wait_for(
            self.session.execute(text(explain_sql)),
            timeout=app_config.sql.query_timeout,
        )
        explain_rows = [dict(row) for row in result.mappings().fetchall()]
        check_explain_plan(
            explain_rows, max_scan_rows=app_config.sql.max_explain_rows
        )

    async def run(self, sql: str) -> list[dict]:
        """执行最终 SQL，并把 SQLAlchemy 行对象转换成前端更易消费的字典列表

        生产化保护：
        - guard_select_sql 做只读白名单校验，写操作/多语句/危险函数直接拒绝
        - asyncio.wait_for 限制执行时长，超时抛 TimeoutError 由上层兜底
        - fetchmany 限制返回行数，避免无 limit 的大结果集占满内存
        """

        guard_select_sql(sql)

        async def _execute() -> list[dict]:
            result = await self.session.execute(text(sql))
            rows = result.mappings().fetchmany(app_config.sql.max_rows)
            return [dict(row) for row in rows]

        try:
            return await asyncio.wait_for(
                _execute(), timeout=app_config.sql.query_timeout
            )
        except asyncio.TimeoutError:
            # 超时后显式回滚当前会话状态，避免脏连接回池
            try:
                await self.session.rollback()
            except Exception:
                pass
            logger.error(f"SQL 执行超过 {app_config.sql.query_timeout}s 被中止")
            raise SQLGuardError(
                f"SQL 执行超过 {app_config.sql.query_timeout} 秒，"
                "请尝试缩小时间范围或增加聚合粒度后重试"
            )
