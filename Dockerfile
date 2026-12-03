# 后端生产镜像：FastAPI + LangGraph 问数 Agent
# 用 Python 3.12 而非本机开发用的 3.14：容器内追求稳定优先
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple/

# uv 官方镜像内置 uv，比 pip 安装快且带锁文件校验
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# 先拷依赖清单再拷代码：依赖不变时利用 Docker 层缓存
COPY pyproject.toml uv.lock README.md ./
COPY app ./app
COPY prompts ./prompts
COPY conf ./conf

RUN uv sync --frozen --no-dev

# uvicorn 多 worker：单进程事件循环喂不满多核；worker 数 = min(2*CPU, 4) 的保守取值
CMD ["uv", "run", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
