"""
生产化认证与数据权限初始化脚本（评审方案 M3/M4）

幂等可重复执行，完成两件事：

1. 认证用户（M3）：meta 库建 app_user 表 + 种子账号（bcrypt 哈希）
   - admin / analyst 两个种子账号，密码从环境变量读取，默认值仅限演示
2. 数仓角色 schema（M4）：dw 库建 dw_analyst schema + 脱敏视图 + 角色账号
   - analyst 连接只能看到 dw_analyst 下的同名视图，PII 列物理不存在
   - 视图与基表同名，LLM 生成的 SQL 不需要任何改动

用法：
  uv run python -m app.scripts.init_prod_auth
"""

import asyncio
import os
import sys

from sqlalchemy import text

from app.conf.app_config import app_config
from app.core.log import logger
from app.models.app_user import AppUserMySQL
from app.models.base import Base

# 种子账号默认密码：仅用于本地/演示环境，生产部署必须通过环境变量覆盖
DEFAULT_ADMIN_PASSWORD = "admin123"
DEFAULT_ANALYST_PASSWORD = "analyst123"

# analyst schema 的视图定义：与基表同名，PII 在视图层被剔除
# dim_customer.customer_name 是真实姓名，脱敏为「首字+**」保留可读性
ANALYST_VIEW_DDL = [
    "CREATE OR REPLACE VIEW dw_analyst.dim_customer AS "
    "SELECT customer_id, CONCAT(LEFT(customer_name, 1), '**') AS customer_name, "
    "gender, member_level FROM dw.dim_customer",
    "CREATE OR REPLACE VIEW dw_analyst.dim_date AS SELECT * FROM dw.dim_date",
    "CREATE OR REPLACE VIEW dw_analyst.dim_region AS SELECT * FROM dw.dim_region",
    "CREATE OR REPLACE VIEW dw_analyst.dim_channel AS SELECT * FROM dw.dim_channel",
    "CREATE OR REPLACE VIEW dw_analyst.dim_product AS SELECT * FROM dw.dim_product",
    "CREATE OR REPLACE VIEW dw_analyst.fact_order AS SELECT * FROM dw.fact_order",
    "CREATE OR REPLACE VIEW dw_analyst.fact_refund AS SELECT * FROM dw.fact_refund",
]


async def init_auth_users(session) -> None:
    """建 app_user 表并种入默认账号（存在则跳过，不改已有密码）"""

    # 只建缺失的表，不触碰 meta 库中其他业务表
    await session.run_sync(
        lambda sync_conn: Base.metadata.create_all(
            sync_conn, tables=[AppUserMySQL.__table__]
        )
    )

    from app.api.security import hash_password

    seeds = [
        ("admin", os.getenv("AUTH_ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD)),
        ("analyst", os.getenv("AUTH_ANALYST_PASSWORD", DEFAULT_ANALYST_PASSWORD)),
    ]
    for username, password in seeds:
        result = await session.execute(
            text("SELECT username FROM app_user WHERE username = :u"),
            {"u": username},
        )
        if result.first() is None:
            await session.execute(
                text(
                    "INSERT INTO app_user (username, password_hash, role, is_active) "
                    "VALUES (:u, :p, :r, 1)"
                ),
                {
                    "u": username,
                    "p": hash_password(password),
                    "r": username,  # 种子账号角色与用户名同名：admin / analyst
                },
            )
            logger.warning(
                f"已创建种子账号 {username}（默认密码，生产请立即修改或删除重建）"
            )
        else:
            logger.info(f"账号 {username} 已存在，跳过种子")


async def init_dw_roles(admin_session) -> None:
    """建 dw_analyst schema、脱敏视图与角色账号（幂等）"""

    analyst_user = app_config.db_dw_analyst.user
    analyst_password = app_config.db_dw_analyst.password

    await admin_session.execute(text("CREATE SCHEMA IF NOT EXISTS dw_analyst"))
    for ddl in ANALYST_VIEW_DDL:
        await admin_session.execute(text(ddl))

    # 角色账号：不存在则创建，存在则同步密码（与 .env 保持一致）
    await admin_session.execute(
        text(
            f"CREATE USER IF NOT EXISTS '{analyst_user}'@'%' "
            f"IDENTIFIED BY '{analyst_password}'"
        )
    )
    await admin_session.execute(
        text(f"ALTER USER '{analyst_user}'@'%' IDENTIFIED BY '{analyst_password}'")
    )
    # 只授权 analyst schema 的 SELECT；基表 dw 不给任何权限（物理隔离）
    await admin_session.execute(
        text(f"GRANT SELECT ON dw_analyst.* TO '{analyst_user}'@'%'")
    )
    await admin_session.execute(text("FLUSH PRIVILEGES"))
    logger.info(f"数仓受限角色就绪：{analyst_user} -> dw_analyst（7 张脱敏视图）")


async def main() -> None:
    meta_engine = None
    try:
        # meta 库：建表 + 种子账号（走 meta 管理账号）
        from sqlalchemy.ext.asyncio import create_async_engine

        meta_cfg = app_config.db_meta
        meta_engine = create_async_engine(
            f"mysql+asyncmy://{meta_cfg.user}:{meta_cfg.password}"
            f"@{meta_cfg.host}:{meta_cfg.port}/{meta_cfg.database}?charset=utf8mb4"
        )
        async with meta_engine.begin() as session:
            await init_auth_users(session)
    finally:
        if meta_engine:
            await meta_engine.dispose()

    # dw 库：角色 schema 与账号（建 schema/用户需要全局 DDL 权限，走 root）
    await apply_dw_roles_with_fallback()


def build_roles_sql() -> str:
    """生成最终 DDL（含环境变量中的账号密码），同时落盘供全新部署复用"""

    analyst_user = app_config.db_dw_analyst.user
    analyst_password = app_config.db_dw_analyst.password
    statements = [
        "CREATE SCHEMA IF NOT EXISTS dw_analyst",
        *ANALYST_VIEW_DDL,
        f"CREATE USER IF NOT EXISTS '{analyst_user}'@'%' IDENTIFIED BY '{analyst_password}'",
        f"ALTER USER '{analyst_user}'@'%' IDENTIFIED BY '{analyst_password}'",
        f"GRANT SELECT, SHOW VIEW ON dw_analyst.* TO '{analyst_user}'@'%'",
        "FLUSH PRIVILEGES",
    ]
    return ";\n".join(statements) + ";\n"


async def apply_dw_roles_with_fallback() -> None:
    """执行角色 DDL：优先直连 root，失败（如容器 root 仅限 localhost）回退 docker exec"""

    import subprocess
    from pathlib import Path

    from sqlalchemy.ext.asyncio import create_async_engine

    sql = build_roles_sql()
    # 落盘：全新部署时可挂到 mysql 容器 /docker-entrypoint-initdb.d 自动执行
    out = Path("docker/mysql/dw_roles.sql")
    out.write_text(
        "-- 由 app/scripts/init_prod_auth.py 生成，勿手工编辑；密码来自 .env\n" + sql,
        encoding="utf-8",
    )
    logger.info(f"角色 DDL 已写入 {out}")

    root_password = os.getenv("MYSQL_ROOT_PASSWORD")
    if not root_password:
        raise RuntimeError("缺少 MYSQL_ROOT_PASSWORD：dw_analyst 角色需要管理员权限创建")

    async def _direct_apply() -> bool:
        engine = create_async_engine(
            f"mysql+asyncmy://root:{root_password}"
            f"@{app_config.db_dw.host}:{app_config.db_dw.port}/dw?charset=utf8mb4"
        )
        try:
            async with engine.begin() as session:
                for stmt in sql.split(";\n"):
                    if stmt.strip():
                        await session.execute(text(stmt))
            return True
        except Exception as e:
            logger.warning(f"root 直连失败（{e}），尝试 docker exec 兜底")
            return False
        finally:
            await engine.dispose()

    applied = await _direct_apply()
    if not applied:
        # 容器内 root@localhost 恒可用，把 DDL 通过 stdin 灌进去
        proc = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "mysql",
                "sh",
                "-c",
                'exec mysql -uroot -p"$MYSQL_ROOT_PASSWORD"',
            ],
            input=sql,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker exec 应用角色 DDL 失败：{proc.stderr}")
    logger.info("数仓受限角色就绪：dw_analyst schema + 7 张脱敏视图 + 角色账号")


if __name__ == "__main__":
    if "--help" in sys.argv or "-h" in sys.argv:
        print(__doc__)
        sys.exit(0)
    asyncio.run(main())
