"""
本地开发启动器

Windows 下 uvicorn 默认创建 ProactorEventLoop，而 psycopg 异步模式（多轮会话
持久化依赖）只支持 SelectorEventLoop。uvicorn 是先建 loop 再导入应用模块，
且在 Windows 上硬编码 Proactor——因此通过 --loop 注入自定义 loop 工厂。

用法：uv run python run_server.py
生产环境（Linux 容器）无此问题，直接用 uvicorn --workers 2 启动。
"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        loop="main:selector_loop_factory",
    )
