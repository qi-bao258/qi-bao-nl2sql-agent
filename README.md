<div align='center'>
  <h1 style="margin-top: 15px;">「电商问数」智能数据分析 Agent</h1>
  <h4><b>qi-bao-nl2sql-agent</b></h4>
  <p><em>基于 LangGraph 的 NL2SQL 智能问数系统：元数据知识库 + 字段/指标/取值混合检索 + 多阶段推理 + SQL 生成校验执行全链路</em></p>
</div>

<div align='center'>

![AI](https://img.shields.io/badge/AI-Agent-00c853?style=flat)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-Agentic%20Workflow-1C3C3C.svg)
![License](https://img.shields.io/badge/License-MIT-green.svg)

[快速开始](#quick-start) • [项目介绍](#project-introduction) • [项目亮点](#features) • [系统架构](#architecture) • [项目结构](#structure) • [常见问题](#faq) • [来源与许可](#license)

</div>

**📢 说明**：这是一个可以直接跑起来的完整项目，不是只调用一次大模型接口的 Demo。

它围绕电商数仓问数场景，先构建元数据知识库，再做字段、指标、字段取值的混合检索，随后用 `LangGraph` 编排多阶段问数流程，完成 SQL 生成、校验、修正、执行和前端流式展示。在此之上还实现了 JWT 登录与角色权限、多轮会话持久化、业务数据导入和 61 条用例的自动化评测回归。换句话说，这里覆盖的是 AI 应用从数据准备、检索增强、智能体编排、接口交付到前端联调的完整工程主线。

> **来源与改编说明**：本项目为个人实践项目，初始版本与整体思路来源于 [ai-agents-from-zero](https://github.com/didilili/ai-agents-from-zero) 中的 [实战项目-电商问数](https://github.com/didilili/ai-agents-from-zero/tree/main/%E5%AE%9E%E6%88%98%E9%A1%B9%E7%9B%AE-%E7%94%B5%E5%95%86%E9%97%AE%E6%95%B0)，业务原型参考自尚硅谷「大模型智能体掌柜问数」。本仓库在其基础上重构了配置管理、补齐了可复现的启动文档，并完成开源工程化整理。原始代码版权归原作者所有，遵循 MIT 协议，详见 [来源与许可](#license)。

[工作台使用指南](docs/workspace-guide.md) · [查看 20 张功能截图](docs/screenshots/README.md) · [指标与计算口径](docs/metric-semantics.md)

![电商问数工作台，包含历史、收藏、组合提问和分类示例](docs/screenshots/workspace-home.png)

<a id="project-introduction"></a>

## 📖 项目介绍

在真实问数场景里，业务同学通常不会写 SQL，数据分析同学也很难随时记住所有表结构、字段含义、指标口径和字段取值。单纯把自然语言问题直接交给大模型，很容易出现表选错、字段选错、指标理解错和 SQL 幻觉等问题。

`电商问数` 要解决的就是这个问题：

- 用户登录后用自然语言提问
- 系统自动召回相关字段、指标和字段取值
- 大模型基于上下文进行分步推理
- 生成 SQL 并校验、执行，查询数据仓库
- 以流式方式返回执行进度、查询结果与自然语言结论

<a id="features"></a>

## ✨ 项目亮点

- **检索 + 推理 + 生成，而不是模型直出 SQL**
    - 先围绕问题召回相关字段、指标和值域，再组织上下文生成 SQL，整体链路更稳、更可控。
- **面向企业问数场景的混合检索**
    - `Qdrant` 负责字段和指标的语义召回。
    - `Elasticsearch` 负责字段取值的全文检索。
    - `MySQL` 负责保存完整、权威的结构化元数据。
- **支持字段、指标、取值三类信息协同召回**
    - 比单纯做表级或字段级检索更贴近真实企业分析流程。
- **从检索到执行的完整可运行链路**
    - 不停留在 Prompt 设计，而是会真实生成 SQL、执行查询，并以流式方式返回结果。
- **JWT 登录与角色权限**
    - `admin` 可用数据导入与全部明细；`analyst` 连接脱敏视图，客户敏感列物理不可见。登录失败响应统一文案，防用户名枚举。
- **多轮问数与会话持久化**
    - 每个会话持有 `thread_id`，追问（如「那华东呢」）由改写节点结合最近几轮历史改写成独立问题后进入检索与生成链路；会话历史通过 Postgres checkpointer 持久化，服务重启不丢失。
- **工程化后端结构清晰**
    - 基于 `FastAPI + LangGraph + Repository + Client Manager` 组织配置、客户端、仓储层、服务层与智能体流程，便于维护和扩展。
- **配套评测回归**
    - 61 条 NL2SQL 评测用例覆盖时间过滤、退款、渠道、多表关联、聚合排序、空结果等场景，报告可接入 CI 门禁。

这套架构适用于以下场景：

- 需要在 `LangGraph` 上构建有明确阶段划分的多节点 Agent 工作流。
- 需要把 `MySQL`、`Qdrant`、`Elasticsearch` 与大模型协同到一个业务闭环中。
- 需要比单次模型调用更可控的链路：先检索、再推理、最后生成并校验 SQL。
- 需要对问数链路的每一层（数据层、检索层、智能体层、服务层、前端层）做出清晰的工程划分。

<a id="architecture"></a>

## 🏗️ 系统架构

![电商问数系统架构图：前端通过 FastAPI 和 SSE 连接后端，LangGraph 问数智能体基于 Jieba、MySQL、Qdrant、Elasticsearch 和 LLM 完成召回、SQL 生成校验执行与结果返回](docs/images/shopkeeper-agent-system-architecture.svg)

项目围绕两条主线展开：

| 主线             | 做什么                                                                   | 涉及模块                                     |
| ---------------- | ------------------------------------------------------------------------ | -------------------------------------------- |
| 元数据知识库构建 | 抽取出数仓中的表、字段、指标和字段取值，写入结构化库、向量库和全文索引 | `MySQL` / `Qdrant` / `Elasticsearch` / `TEI` |
| 自然语言问数     | 基于用户问题完成召回、上下文整理、SQL 生成校验执行，并把过程流式返回前端 | `LangGraph` / `FastAPI` / `SSE` / `React`    |

<a id="screenshots"></a>

## 📸 功能截图

[浏览全部 20 张截图](docs/screenshots/README.md) · [移动端预览](docs/screenshots/README.md#移动端)

> 截图来自本地前端的隔离演示会话。图表和表格使用仓库自带的样例数仓与评测 SQL 计算，执行流程、结果解读和归因文案为演示回放。

### 组合提问

![选择时间、指标和维度组合问题](docs/screenshots/workspace-builder.png)

### 查看问数结果

![回答卡片中的图表、数据和解读](docs/screenshots/workspace-results.png)

### 数据总览与导入

![数据总览与导入模板](docs/screenshots/workspace-data.png)

## 🛠️ 项目技术栈

| 模块       | 技术                              | 作用                                           |
| ---------- | --------------------------------- | ---------------------------------------------- |
| 分析数仓   | `MySQL`                           | 模拟事实表、维度表和分析型查询环境             |
| 元数据库   | `MySQL` / `SQLAlchemy`            | 保存表、字段、指标、字段指标关系等结构化元数据 |
| 向量检索   | `Qdrant`                          | 保存字段和指标向量，支持语义召回               |
| 全文检索   | `Elasticsearch`                   | 保存字段真实取值，支持关键词和值域检索         |
| Embedding  | `TEI` / `BAAI/bge-large-zh-v1.5`  | 将字段、指标、问题等文本转成向量               |
| 智能体编排 | `LangGraph`                       | 组织多阶段问数工作流                           |
| 会话持久化 | `PostgreSQL` / LangGraph checkpointer | 按 `thread_id` 持久化多轮对话历史          |
| 模型接入   | `LangChain`                       | 封装 LLM 与 Embedding 调用                     |
| 后端接口   | `FastAPI`                         | 提供问数 API、依赖注入和生命周期管理           |
| 认证鉴权   | `PyJWT` / `bcrypt`                | JWT 登录、角色门禁与令牌续期                   |
| SQL 防护   | `sqlglot`                         | 只读白名单静态校验，拦截写操作与危险语句       |
| 流式协议   | `SSE`                             | 实时返回节点进度、查询结果和错误消息           |
| 前端       | `React` / `Vite` / `Tailwind CSS` | 提供聊天式问数界面和流程展示                   |
| 日志追踪   | `ContextVar` / `loguru`           | 为并发请求注入 request_id，便于排查链路        |
| 依赖管理   | `uv` / `pnpm`                     | 管理 Python 后端和前端依赖                     |

<a id="structure"></a>

## 📁 项目结构

```text
qi-bao-nl2sql-agent/
├── app/
│   ├── agent/            # LangGraph 图、状态、上下文和各类节点
│   ├── api/              # FastAPI 路由、依赖注入、生命周期和请求结构
│   ├── clients/          # MySQL、Qdrant、Elasticsearch、Embedding 客户端管理
│   ├── conf/             # 配置 dataclass 与配置加载工具
│   ├── core/             # 日志、request_id 上下文、SQL 防护等通用能力
│   ├── entities/         # 更贴近业务语义的数据对象
│   ├── models/           # SQLAlchemy ORM 模型
│   ├── prompt/           # Prompt 加载工具
│   ├── repositories/     # MySQL、Qdrant、Elasticsearch 数据访问层
│   ├── scripts/          # 元数据构建、fixtures 生成、评测、生产初始化等脚本
│   └── services/         # 元数据构建、问数查询和数据导入服务
├── conf/                 # app_config.yaml、meta_config.yaml
├── docker/               # Docker Compose（开发/生产）、MySQL 初始化 SQL、Caddy 配置、Embedding 挂载目录
├── docs/                 # README 引用的架构图、界面截图与设计文档
├── evals/                # NL2SQL 评测用例（nl2sql_cases.jsonl）与报告输出
├── frontend/             # React + Vite + Tailwind CSS 前端项目
├── prompts/              # SQL 生成、修正、过滤等 Prompt 模板
├── tests/                # pytest 单元测试（SQL 防护、检索、导入、会话等）
├── .env.example          # 环境变量模板（大模型 Key 与数据库连接）
├── main.py               # FastAPI 应用入口
├── run_server.py         # 本地开发启动器（Windows 事件循环适配）
└── pyproject.toml        # Python 项目依赖与工具配置
```

<a id="quick-start"></a>

## 🚀 快速开始

当前仓库已经包含一套可直接启动的本地开发环境，你可以按照以下顺序启动项目。

### 1. 准备环境

| 依赖 | 版本要求 | 说明 |
| --- | --- | --- |
| Python | `>= 3.12` | 开发环境为 3.14 |
| uv | 最新稳定版 | Python 依赖管理 |
| Docker + Compose | 支持 `compose` 子命令 | 运行 MySQL / PostgreSQL / Elasticsearch / Qdrant / TEI |
| Node.js | `>= 18` | 前端构建 |
| pnpm | `>= 10`（`corepack enable` 可直接启用） | 前端依赖管理，版本由 `package.json` 的 `packageManager` 锁定 |

> 首次启动需要拉取约 1.5 GB 镜像，并额外下载 1.3 GB 嵌入模型，请预留磁盘空间与下载时间。

### 2. 克隆项目

```bash
git clone https://github.com/qi-bao258/qi-bao-nl2sql-agent.git
cd qi-bao-nl2sql-agent
```

### 3. 安装后端依赖

```bash
uv sync
```

### 4. 配置环境变量

```bash
cp .env.example .env
```

编辑 `.env`，至少填写大模型 Key：

```bash
LLM_API_KEY=your_real_api_key
```

`.env` 同时被两处读取：后端通过 `python-dotenv` 加载（`app/conf/app_config.py`），Docker Compose 通过 `--env-file` 加载。因此数据库账号与端口**只维护这一份**，两端自动一致。

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `LLM_API_KEY` | 无 | 大模型 API Key，必填 |
| `APP_ENV` | `dev` | 运行环境；`prod` 下缺 `JWT_SECRET` 会拒绝启动 |
| `JWT_SECRET` | 空 | JWT 签名密钥；dev 未配置时用随机临时密钥（重启即失效），生产必须显式配置 |
| `DB_HOST` | `localhost` | 后端连接 MySQL 的主机 |
| `DB_PORT` | `3306` | 后端连接端口，同时作为容器端口映射；宿主 3306 被本机 MySQL 占用时改为 `13306` 等 |
| `DB_USER` | `shopkeeper` | 应用数据库账号（须具备 meta/dw 的读写权限，导入功能依赖） |
| `DB_PASSWORD` | `change_me_local_only` | 应用数据库口令 |
| `MYSQL_ROOT_PASSWORD` | `change_me_root` | 容器 root 口令，仅容器初始化使用 |
| `DW_DB_USER` / `DW_DB_PASSWORD` | 空 | 数仓只读账号（仅 `SELECT`），未配置时回退 `DB_USER` |
| `DW_WRITE_DB_USER` / `DW_WRITE_DB_PASSWORD` | 空 | 数据导入专用写账号，未配置时回退 `DB_USER` |
| `DW_ANALYST_DB_USER` / `DW_ANALYST_DB_PASSWORD` | `dw_analyst` | analyst 角色专用连接（指向脱敏视图 schema `dw_analyst`） |
| `CHECKPOINT_DB_URL` | 空 | LangGraph 会话持久化连接串；为空时回退进程内 `InMemorySaver`（重启即丢） |
| `QDRANT_HOST` / `QDRANT_PORT` | `localhost` / `6333` | Qdrant 连接地址 |
| `ES_HOST` / `ES_PORT` / `ES_INDEX_NAME` | `localhost` / `9200` / `value_index` | Elasticsearch 连接地址与索引名 |
| `EMBEDDING_HOST` / `EMBEDDING_PORT` | `localhost` / `8081` | TEI 嵌入服务地址 |
| `CORS_ORIGINS` | 空 | 前后端跨域部署时声明允许的前端来源（逗号分隔），同域/代理部署无需配置 |

> 以上默认口令仅用于本地开发环境，请勿用于公网或生产部署。

如需启用多轮会话持久化（推荐，本地开发也建议配置），在 `.env` 中加入：

```bash
CHECKPOINT_DB_URL=postgresql://langgraph:langgraph_ckpt@localhost:15432/langgraph
```

账号口令对应 `docker/docker-compose.yaml` 中 Postgres 服务的默认值，可用 `CHECKPOINT_DB_PASSWORD` 覆盖。

默认对接硅基流动，配置位于 `conf/app_config.yaml`：

```yaml
llm:
  model_name: zai-org/GLM-5.3-Flash
  api_key: ${oc.env:LLM_API_KEY}
  base_url: https://api.siliconflow.cn/v1
```

如需使用其他兼容 OpenAI 接口的平台，修改 `model_name` 与 `base_url` 即可。若报 `Model disabled`，说明该模型已被上游下线，可用 `GET /v1/models` 查询当前账号可用的模型名。

### 5. 准备 Embedding 模型

`TEI` 容器需要加载 `BAAI/bge-large-zh-v1.5`。模型目录体积约 1.3 GB（其中 `pytorch_model.bin` 单文件 1.2 GB），已通过 `.gitignore` 排除，不会随仓库分发，需自行下载到挂载路径：

```bash
uv run hf download BAAI/bge-large-zh-v1.5 --local-dir docker/embedding/bge-large-zh-v1.5
```

国内网络直连 `huggingface.co` 容易超时，使用镜像站：

```bash
HF_ENDPOINT=https://hf-mirror.com uv run hf download BAAI/bge-large-zh-v1.5 --local-dir docker/embedding/bge-large-zh-v1.5
```

Windows PowerShell 写法：

```powershell
$env:HF_ENDPOINT = "https://hf-mirror.com"
uv run hf download BAAI/bge-large-zh-v1.5 --local-dir docker/embedding/bge-large-zh-v1.5
```

下载完成后确认目录中存在 `config.json` 与 `pytorch_model.bin`。缺少 `config.json` 时，`embedding` 容器会因 `config.json not found` 反复重启。

### 6. 启动 Docker 基础服务

```bash
docker compose -f docker/docker-compose.yaml --env-file .env up -d
```

> `--env-file .env` 不可省略。Compose 的 project directory 是 `docker/`，默认只读 `docker/.env`；不加该参数时，端口与数据库账号会回落到默认值，与 `.env` 里的配置不一致。

默认端口：

| 服务          | 宿主端口 | 说明 |
| ------------- | -------- | ---- |
| MySQL         | `3306`   | 可用 `DB_PORT` 覆盖（本机 3306 被占用时建议 `13306`） |
| PostgreSQL    | `15432`  | LangGraph 会话持久化（AsyncPostgresSaver） |
| Elasticsearch | `9200`   | 单节点，关闭安全认证 |
| Kibana        | `5601`   | 可选，用于查看索引 |
| Qdrant        | `6333`   | HTTP，`6334` 为 gRPC |
| Embedding     | `8081`   | TEI，CPU 模式 |

`docker/mysql/` 下的初始化 SQL（`meta.sql`、`dw.sql`、`dw_roles.sql`、`ops.sql`）只在 **MySQL 数据卷为空时**执行。若复用了旧数据卷，初始化会被跳过，`meta` 库可能不存在，表现为第 7 步构建时报错。此时先清理数据卷再重建：

```bash
docker compose -f docker/docker-compose.yaml --env-file .env down -v
docker compose -f docker/docker-compose.yaml --env-file .env up -d
```

> `down -v` 会同时删除 MySQL、PostgreSQL、Elasticsearch、Qdrant 的数据卷，仅用于本地重置。

`embedding` 服务首次启动需要预热模型，CPU 环境下约 1~2 分钟。预热期间 `8081` 端口能建立 TCP 连接但不返回响应，属正常现象，不是服务挂死。确认就绪：

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8081/health
```

返回 `200` 后再继续下一步。

### 7. 初始化认证与构建元数据知识库

先初始化认证与数仓角色（幂等脚本，可重复执行）：

```bash
uv run python -m app.scripts.init_prod_auth
```

该脚本完成两件事：

- 在 `meta` 库建 `app_user` 表并种子两个账号：`admin` / `analyst`（密码从环境变量 `AUTH_ADMIN_PASSWORD` / `AUTH_ANALYST_PASSWORD` 读取，默认 `admin123` / `analyst123`，仅限本地演示）。
- 在 `dw` 库建 `dw_analyst` schema + 7 张脱敏视图与 `dw_analyst` 角色账号，analyst 连接只能看到脱敏视图，PII 列物理不存在。

再构建元数据知识库：

```bash
uv run python -m app.scripts.build_meta_knowledge -c conf/meta_config.yaml
```

这一步会把表字段元数据写入 MySQL，把字段和指标向量写入 Qdrant，并把字段真实取值写入 Elasticsearch。

#### 数仓 fixtures 再生成（可选）

数仓演示数据由固定种子的生成器产出（7 个连续季度 2025Q1~2026Q3，含渠道维度表 `dim_channel`、退款事实表 `fact_refund`，可重复生成）：

```bash
# 只重新生成 docker/mysql/dw.sql（供全新部署的 MySQL 容器初始化）
uv run python -m app.scripts.generate_dw_fixtures

# 同时把生成结果直接应用到当前运行中的 MySQL（本地联调，免重建容器）
uv run python -m app.scripts.generate_dw_fixtures --apply
```

应用后需要重建元数据知识库（上一条命令），新表/新指标才会进入召回索引。

### 8. NL2SQL 评测回归（可选）

```bash
# 通用评测（61 条用例，走完整问数链路，含 LLM 调用）
uv run python -m app.scripts.run_eval

# 冒烟：只跑前 N 条
uv run python -m app.scripts.run_eval --limit 5

# 按标签过滤（时间过滤/退款/渠道/多表关联/聚合排序/空结果）
uv run python -m app.scripts.run_eval --tags 退款,渠道

# 独立业务口径评测（含跨期退款、复购率、客单价等）
uv run python -m app.scripts.run_eval --cases evals/metric_cases.jsonl

# 使用已有报告在当前只读数仓重新执行 SQL，不调用模型
uv run python -m app.scripts.run_eval --replay-report evals/reports/<报告文件>.json

# 调整并发度与报告目录
uv run python -m app.scripts.run_eval --concurrency 3 --report-dir evals/reports

# 只重跑上次报告中的 fail/error 用例
uv run python -m app.scripts.run_eval --retry-report evals/reports/<报告文件>.json
```

通用集包含 61 条用例，[业务口径集](evals/metric_cases.jsonl)另含 6 条。示例召回使用独立文件 conf/sql_examples.jsonl。运行器比较行值和重复次数，允许一致的列别名、列顺序变化。标记 order_sensitive 的用例必须按参考顺序返回。可验证的时间与名次展示差异会记录在 presentation。重放按当前数据重新计算，不能替代重新调用模型的全量评测。

报告保存在 evals/reports/，含 SQL、差异摘要、延迟分位数、模型调用数及供应商返回的 Token 用量。失败会以非零码退出。报告可能包含业务数据，请限制访问范围。详见[指标口径](docs/metric-semantics.md)和[运行与验收](docs/agent-validation.md)。

### 9. 启动后端

```bash
uv run python run_server.py
```

> Windows 下 uvicorn 默认使用 ProactorEventLoop，与 psycopg 异步模式（会话持久化依赖）不兼容，`run_server.py` 会注入 SelectorEventLoop 工厂；非 Windows 平台无此限制，生产环境直接用 `uvicorn main:app --workers 2` 启动（见 `Dockerfile`）。

后端启动后：

- 页面接口基址：`http://127.0.0.1:8000`
- 无鉴权健康探针：`GET /healthz`

主要接口一览（除 `/healthz` 与登录外均需 JWT）：

| 接口 | 方法 | 说明 |
| --- | --- | --- |
| `/api/auth/login` | POST | 用户名密码换 JWT |
| `/api/auth/refresh` | POST | 有效旧令牌换新令牌（滚动续期） |
| `/api/auth/me` | GET | 当前登录用户信息 |
| `/api/query` | POST | 自然语言问数，SSE 流式返回 |
| `/api/dw/overview` | GET | 数仓各表行数与样例（数据总览弹窗） |
| `/api/import/targets` / `/api/import/{target}` / `/api/import/logs` | GET / POST | CSV/XLSX 数据导入（仅 admin） |

问数请求示例：

```json
{
    "query": "统计华北地区的销售总额",
    "thread_id": "可选，同一 thread_id 延续多轮对话"
}
```

SSE 消息类型：

| 类型       | 含义         |
| ---------- | ------------ |
| `progress` | 节点执行进度 |
| `result`   | 查询结果与实际执行的 SQL |
| `summary`  | 自然语言结论 |
| `error`    | 全局异常消息 |

### 10. 启动前端

```bash
cd frontend
corepack pnpm install
corepack pnpm dev
```

页面地址：`http://127.0.0.1:5173`，使用种子账号登录（默认 `admin` / `admin123` 或 `analyst` / `analyst123`）。

前端通过 Vite 代理把 `/api` 转发到后端，默认目标为 `http://127.0.0.1:8000`。若后端换了端口（例如 8000 被其他服务占用后改用 8001），修改前端环境变量：

```bash
cd frontend
cp .env.example .env
```

```bash
VITE_DEV_PROXY_TARGET=http://127.0.0.1:8001
```

> 前端以 pnpm 为唯一包管理器（`package.json` 已声明 `packageManager` 为 pnpm 10）。混用 npm 会额外生成 `package-lock.json`，与 `pnpm-lock.yaml` 冲突。

## 🌐 生产部署（可选）

本地验证通过后，仓库提供一套容器化生产方案：

```bash
# 1. 构建前端静态产物
cd frontend && corepack pnpm build

# 2. 在 .env 中配置生产必填项：APP_ENV=prod、JWT_SECRET、CHECKPOINT_DB_URL、
#    数据库与 LLM 的生产口令，可选 SITE_ADDRESS（生产域名）

# 3. 启动生产栈（backend + caddy 叠加在基础服务之上）
cd docker
docker compose -f docker-compose.yaml -f docker-compose.prod.yaml up -d --build
```

该方案的行为：

- `backend` 服务基于根目录 `Dockerfile`（Python 3.12-slim + uv），以 `uvicorn --workers 2` 多进程启动，`/healthz` 作容器 healthcheck。
- `caddy` 负责 TLS 终止、前端静态托管（`frontend/dist`）与 `/api` 反代；`SITE_ADDRESS` 填生产域名时自动申请 Let's Encrypt 证书，填 `localhost` 时自动自签。
- MySQL / PostgreSQL / Elasticsearch / Qdrant / Embedding 的端口全部收敛到 `127.0.0.1`，不对局域网暴露。

此外，前端也支持部署到 Cloudflare Workers（`frontend/wrangler.jsonc` + `worker/bridge.ts`，静态资源 + WebSocket 桥接本地后端），适用于后端留在本机、前端上公网的场景：

```bash
cd frontend
npx wrangler deploy
# 本地后端通过桥接客户端连到 Worker：
uv run python app/scripts/cf_bridge_client.py wss://<你的 Worker 域名>/ws
```

<a id="faq"></a>

## ❓ 常见问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `bind: Only one usage of each socket address` | 宿主 3306 已被本机 MySQL 服务占用 | 在 `.env` 设 `DB_PORT=13306`，容器映射与后端连接会同步变化 |
| 构建元数据时报 `Unknown database 'meta'` | 复用了非空 MySQL 数据卷，initdb 脚本被跳过 | `docker compose -f docker/docker-compose.yaml --env-file .env down -v` 后重新 `up -d` |
| `embedding` 反复重启，日志报 `config.json not found` | 模型目录为空或下载未完成 | 按第 5 步重新下载，确认 `config.json` 与 `pytorch_model.bin` 存在 |
| 请求 `8081/health` 无响应 | TEI 正在预热模型 | 等待 1~2 分钟，返回 `200` 后再继续 |
| LLM 调用返回 `Model disabled` | 配置的模型已被上游下线 | 用 `GET /v1/models` 查可用模型，修改 `model_name` |
| `uv sync` 长时间无进展 | 环境变量 `HTTP_PROXY` 劫持了下载 | 清除代理变量后重试，或改用国内镜像源 |
| 问数结果为空或字段选错 | 元数据知识库未构建 | 执行第 7 步，并确认 MySQL、Qdrant、Elasticsearch 三处均有数据 |
| 登录后 analyst 问数报错 | 未执行 `init_prod_auth`，`dw_analyst` schema 不存在 | 执行 `uv run python -m app.scripts.init_prod_auth`（幂等） |
| 多轮追问在重启后丢失上下文 | 未配置 `CHECKPOINT_DB_URL`，回退到进程内 `InMemorySaver` | 按第 4 步配置 Postgres 连接串并确认 `postgres` 容器在运行 |

## 🚧 能力边界

本项目聚焦智能问数链路本身，生产治理能力仅覆盖其中已实现的部分，以下能力仍未包含：

- 多租户隔离
- 查询缓存、限流和性能治理
- 监控告警、链路追踪平台和灰度发布
- 分布式横向扩展（会话持久化依赖单实例 Postgres）

已实现的部分：

- 用户登录、角色权限（JWT + admin/analyst 双角色）与数据脱敏（analyst 走 `dw_analyst` 脱敏视图）
- 跨进程的会话持久化（Postgres checkpointer，配置 `CHECKPOINT_DB_URL` 即启用）
- 自动化评测回归（61 条用例 + JSON 报告 + 非零退出码）

本项目刻意把范围收在「检索 → 推理 → SQL 生成与校验 → 流式返回」这条主链路上，并在此基础上补齐登录权限、会话记忆与评测回归：把每一层的职责划分清楚、把链路真正跑通并可验证，为后续接入更多企业级能力留出清晰边界。

## ⚠️ 安全提示

本项目会执行大模型生成的 SQL。链路已内置多层防护，但仍需正确的部署姿势配合：

- **认证主门禁**：所有业务接口统一走 JWT 登录（`/api/auth/login` 签发，默认 24h 有效，支持滚动续期），除登录与 `/healthz` 外的所有接口都要求携带有效令牌。
- **SQL 只读白名单**：执行与校验前经 `app/core/sql_guard.py` 静态校验，仅放行单条 SELECT（含 UNION/CTE），拒绝写操作、多语句、注释、`INTO OUTFILE` 与危险函数（`sleep`/`benchmark` 等）。
- **执行边界**：SQL 执行带超时（默认 15s）与最大返回行数（默认 500），配置见 `conf/app_config.yaml` 的 `sql` 段。
- **修正闭环**：校验失败最多自动修正 2 次后进入兜底节点，以结构化错误收尾，不会无限重试。
- **纵深防御**：后端连接 `dw` 库默认走只读账号（`DW_DB_USER`/`DW_DB_PASSWORD`，仅 `GRANT SELECT`），即使上游防线全部失守，数据库层也拒绝任何写操作；未配置时回退到通用账号 `DB_USER`。数据导入走独立的写账号（`DW_WRITE_DB_USER`），与问数只读链路隔离。
- **数据脱敏**：`analyst` 角色通过 `dw_analyst` schema 下的同名视图访问数仓，客户姓名等 PII 列在视图层被脱敏或剔除，LLM 生成的 SQL 无需任何改动。
- **审计日志**：登录成功/失败、问数执行等关键动作写入审计日志；登录失败统一返回同一句 401 文案，防用户名枚举。

- 数据库默认绑定本地端口，公网部署请使用生产栈（中间件端口收敛至 `127.0.0.1`，Caddy 提供 TLS），或自行加 TLS 与网络访问控制。
- 种子账号默认口令（`admin123` / `analyst123`）与 `.env` 中的默认口令均为公开占位值，请勿用于任何可被外部访问的环境。

<a id="license"></a>

## 📄 来源与许可

本项目采用 [MIT License](LICENSE)。

- 初始版本与项目思路来源于 [ai-agents-from-zero](https://github.com/didilili/ai-agents-from-zero) 的「实战项目-电商问数」，业务原型参考尚硅谷「大模型智能体掌柜问数」课程。
- 依据 MIT 协议，原始版权声明（`Copyright (c) 2026 didilili`）已在 [LICENSE](LICENSE) 中完整保留，本仓库的修改同样以 MIT 协议发布。
- `docker/elasticsearch/plugins/elasticsearch-analysis-ik-8.19.10.zip` 为 [elasticsearch-analysis-ik](https://github.com/infinilabs/analysis-ik) 中文分词插件，遵循 Apache-2.0 协议。

## 🙏 致谢

- [LangGraph](https://github.com/langchain-ai/langgraph) / [LangChain](https://github.com/langchain-ai/langchain)：智能体编排与模型接入
- [Qdrant](https://github.com/qdrant/qdrant) / [Elasticsearch](https://github.com/elastic/elasticsearch)：向量检索与全文检索
- [Text Embeddings Inference](https://github.com/huggingface/text-embeddings-inference) / [BAAI/bge-large-zh-v1.5](https://huggingface.co/BAAI/bge-large-zh-v1.5)：嵌入服务与中文向量模型
- [FastAPI](https://github.com/fastapi/fastapi) / [Vite](https://github.com/vitejs/vite)：后端接口与前端构建
