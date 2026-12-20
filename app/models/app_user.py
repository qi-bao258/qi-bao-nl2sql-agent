"""
`app_user` ORM 模型

定义元数据库中 app_user 表对应的 ORM 模型。
这张表承载 JWT 登录体系的用户凭证与角色，是数据权限（M4）的角色来源：
- password_hash 只存 bcrypt 哈希，永远不存明文
- role 与 dw_roles.sql 中的数仓 schema 账号一一对应（admin -> dw，analyst -> dw_analyst）
"""

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AppUserMySQL(Base):
    """应用用户表对应的 ORM 模型"""

    __tablename__ = "app_user"

    username: Mapped[str] = mapped_column(
        String(64), primary_key=True, comment="登录用户名"
    )
    password_hash: Mapped[str] = mapped_column(
        String(128), comment="bcrypt 密码哈希"
    )
    # 角色取值见 security.VALID_ROLES；同时决定数仓连接使用哪个 schema 账号
    role: Mapped[str] = mapped_column(String(32), comment="角色：admin / analyst")
    is_active: Mapped[bool] = mapped_column(
        default=True, comment="禁用后立即无法通过令牌刷新获取访问权"
    )
    # 首次改密时保留原会话与收藏的命名空间。
    history_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), comment="创建时间"
    )
