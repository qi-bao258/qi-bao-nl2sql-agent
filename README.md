<div align="center">
  <h1>「电商问数」对话式经营分析系统</h1>
  <h4>qi-bao-nl2sql-agent</h4>
  <p><em>用中文查询订单与退款，沿着图表、SQL 和指标口径核对每个数字。</em></p>

![NL2SQL](https://img.shields.io/badge/AI-NL2SQL-176553)
![LangGraph](https://img.shields.io/badge/LangGraph-Agent-1C3C3C)
![FastAPI](https://img.shields.io/badge/FastAPI-SSE-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-3178C6?logo=react&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[2 核 2G 轻量部署](docs/deployment-lite.md) • [快速开始](#quick-start) • [核心能力](#features) • [功能截图](#screenshots) • [系统架构](#architecture) • [技术实现](#implementation) • [接口契约](#api)

</div>

![电商问数工作台，含分类示例、历史会话、收藏和管理员入口](docs/screenshots/workspace-home.png)

<a id="project-introduction"></a>

## 从一句经营问题到一张可核对的报表

**“2025 年各渠道的销售额是多少？”** 在工作台输入这个问题，查看各渠道的排名和金额，再追问“只看华东，按月拆分”。如果某个月的表现异常，可以继续比较上月，检查哪些渠道或品类贡献了变化。

核对结果时，展开 SQL 看时间范围与分组，打开「指标口径」确认销售额是否扣除退款，最后筛选明细并导出 CSV。仓库提供电商样例数仓、指标定义和评测用例，便于在本地复现这条分析路径。

[工作台使用指南与 FAQ](docs/workspace-guide.md) · [指标与计算口径](docs/metric-semantics.md) · [评测方法与结果](docs/agent-validation.md) · [完整图集 · 25 张](docs/screenshots/README.md)

<a id="features"></a>

## ✨ 核心能力

- **会话式问数**。用时间、指标和维度组合问题。系统结合历史补全追问，遇到歧义时可请求澄清，也能直接回答指标解释类问题。
- **业务口径与 SQL 生成**。并行检索字段、字段取值、业务指标和相似 SQL 示例，筛选候选表与指标，补充关联条件后生成查询。
- **可核对的分析结果**。工作台分步显示执行进度、SQL、表格、图表和文字解读。表格支持排序、筛选和 CSV 导出。
- **变化归因**。围绕比较周期与基准，按维度拆解差异。贡献值用于定位变化来源，业务原因仍需结合活动、库存等外部证据判断。
- **成员与数据管理**。管理员可创建或删除其他账号、导入业务数据、配置全站模型。分析师从脱敏视图查询数据。
- **日常复用**。历史和收藏按账号区分。桌面端可收起侧栏，手机端可从菜单回到之前的会话。

<a id="screenshots"></a>

## 🖼️ 功能截图

> 截图来自隔离演示会话。图表和表格使用仓库样例数据及评测 SQL 计算，流程、解读、归因和管理操作使用演示回放。截图不包含真实用户凭据。

### 提问、追问与归因

![问数回答中的渠道对比、数据表格与解读](docs/screenshots/workspace-results.png)

| 组合提问 | 继续追问 | 分析变化 |
| --- | --- | --- |
| ![组合时间、指标和维度](docs/screenshots/workspace-builder.png) | ![会话追问](docs/screenshots/workspace-followup.png) | ![比较基准与归因](docs/screenshots/workspace-diagnosis.png) |

### 核对数据与管理工作台

| 查看执行流程 | 核对 SQL | 筛选与导出 |
| --- | --- | --- |
| ![执行流程](docs/screenshots/workspace-flow.png) | ![SQL](docs/screenshots/workspace-sql.png) | ![筛选与导出](docs/screenshots/workspace-filter.png) |

| 用户管理 | 工作台模型配置 |
| --- | --- |
| ![开通账号与成员列表](docs/screenshots/workspace-members.png) | ![主模型和轻量模型的配置表单](docs/screenshots/workspace-models.png) |

[注册账号](docs/screenshots/workspace-register.png) · [删除成员](docs/screenshots/workspace-delete.png) · [使用说明](docs/screenshots/workspace-accounts.png) · [数据导入](docs/screenshots/workspace-data.png) · [移动端](docs/screenshots/README.md#移动端) · [全部截图](docs/screenshots/README.md)

<a id="architecture"></a>

## 🏗️ 系统架构

```mermaid
flowchart TD
    UI["React 工作台"] -->|JWT + 问题| API["FastAPI"]
    API -->|按账号与角色隔离会话| G["LangGraph"]
    G --> R["问题改写与意图识别"]
    R -->|口径解释或信息不足| A["直接回答或请求澄清"]
    R -->|变化分析| D["比较基准与维度拆解"]
    R -->|数据查询| K["并行召回字段、取值、指标与 SQL 示例"]
    K --> F["筛选表与指标，补充上下文"]
    F --> S["生成 SQL"]
    S --> V{"SQL 校验"}
    V -->|可修正| C["修正 SQL"]
    C --> V
    V -->|通过| Q["按角色查询 MySQL"]
    V -->|无法通过| E["失败说明"]
    Q --> X["结果解读与图表"]
    A & D & E & X -->|SSE| UI
```

### 问数链路中的数据

| 阶段 | 数据来源 | 核对方法 |
| --- | --- | --- |
| 理解问题 | 本轮问题、会话历史、业务指标 | 看追问是否保留了上一轮的时间、地区和渠道 |
| 检索知识 | MySQL 元数据、Qdrant 向量、Elasticsearch 取值索引 | 对照指标定义与问题中出现的业务名称 |
| 执行查询 | 订单与退款事实表、时间及商品等维表 | 展开 SQL，检查日期字段、过滤条件、关联和分组 |
| 解释结果 | 实际返回的行、汇总值及比较基准 | 核对表格与单位，必要时导出明细复算 |

<a id="implementation"></a>

## 🛠️ 技术实现

| 模块 | 选型与职责 |
| --- | --- |
| 工作流 | LangGraph 管理分支、并行检索与会话状态，LangChain 接入 OpenAI 兼容模型 |
| 混合检索 | TEI 提供中文向量，Qdrant 检索语义候选，Elasticsearch 检索字段取值 |
| 数据访问 | SQLAlchemy 异步访问 MySQL，SQL 校验与数据库角色共同约束查询 |
| 会话与缓存 | 可选 PostgreSQL 检查点保存跨轮状态，进程内缓存复用符合条件的独立首问 |
| 接口与界面 | FastAPI 通过 SSE 返回进度和结果，React、TypeScript 与 Vite 构建工作台 |
| 认证 | bcrypt 存储密码哈希，JWT 标识账号与角色，受保护请求再次检查账号状态 |

### 一个容易算错的例子

“本月发生了多少退款”和“本月下单的订单退了多少钱”使用不同的时间条件。前者按退款发生时间筛选，后者需要先限定下单时间，再关联退款。核对时先看日期字段，再看是否对同一订单重复计数。详见[指标口径](docs/metric-semantics.md)。

## 📁 项目结构

```text
app/
├── agent/          LangGraph 工作流、检索、指标和节点
├── api/            认证、问数、数据概览与导入接口
├── core/           SQL 校验、缓存、模型配置和用量统计
├── repositories/   MySQL、Qdrant 和 Elasticsearch 访问
├── services/       问数服务与流式输出
└── scripts/        账号初始化、知识构建与评测
conf/               服务配置、数仓元数据与相似 SQL 示例
prompts/            问题改写、SQL 生成、修正与归因提示词
frontend/           工作台与前端测试
docker/             基础服务、样例 SQL 与部署配置
evals/              通用用例、业务口径用例
tests/              后端测试
docs/               使用指南、截图与验收记录
```

<a id="quick-start"></a>

## 🚀 快速开始

### 选择部署版本

| 版本 | 检索与进程 | 适用场景 |
| --- | --- | --- |
| Full（默认） | 本地 TEI、Elasticsearch、Qdrant，生产默认 2 个 Worker | 开发、完整检索与评测 |
| [Lite](docs/deployment-lite.md) | 云端向量 API 或本地词法向量、MySQL 精确匹配与 BM25、Qdrant，单 Worker | 2 核 2G 的低并发演示 |

Lite 使用独立的 `.env.lite`、数据卷和部署脚本，预编译前端无需在服务器安装 Node.js。下面的快速开始适用于 Full。

### 1. 准备环境

准备 Python 3.12 或更高版本、uv、Docker Compose、Node.js 24 和 pnpm 10。以下示例在仓库根目录执行。首次运行需要下载容器镜像与中文向量模型。

```bash
git clone https://github.com/qi-bao258/qi-bao-nl2sql-agent.git
cd qi-bao-nl2sql-agent
uv sync
cp .env.example .env
```

PowerShell 可用 `Copy-Item .env.example .env`。已有配置的环境请保留原文件。

### 2. 设置账号与模型

首次部署前编辑 `.env`。将 `AUTH_ADMIN_PASSWORD` 和 `AUTH_ANALYST_PASSWORD` 取消注释并分别设置密码。初始化脚本只创建缺失的种子账号，修改变量不会重置已有账号。

| 配置项 | 使用说明 |
| --- | --- |
| `DB_USER`、`DB_PASSWORD`、`MYSQL_ROOT_PASSWORD` | 示例中的 `didilili` 与样例 SQL 的授权对象配套。更换用户名时同步调整授权。已有数据卷沿用原凭据 |
| `DW_DB_USER`、`DW_DB_PASSWORD` | 配置独立的数仓只读用户。未配置时回退到应用数据库连接，回退账号可能有写权限 |
| `DW_WRITE_DB_USER`、`DW_WRITE_DB_PASSWORD` | 数据导入专用连接。未指定时复用应用数据库连接 |
| `JWT_SECRET`、`APP_ENV` | 生产环境设置 `APP_ENV=prod` 和独立的随机签名密钥。开发环境不填密钥时重启会使旧令牌失效 |
| `ALLOW_REGISTRATION` | 开发默认开启，生产默认关闭。设为 `false` 后仅管理员可创建账号 |
| `CHECKPOINT_DB_URL` | 可选的 PostgreSQL 连接，用于跨重启保存多轮状态。基础 Compose 的宿主端口为 15432 |

#### 在工作台填写 API Key

启动后以管理员身份打开 **侧栏 → 模型配置**，或从 **使用说明 → 账号与模型** 直接进入。

1. 核对服务地址和模型 ID，填写主模型 API Key。轻量模型留空时复用主模型。如需独立密钥，取消「共用主模型密钥」。
2. 点击「测试连接」验证服务，可能产生调用费用。点击「保存工作台配置」后，对所有成员的后续网页问数生效。保存只检查格式。
3. 已保存的密钥不会回显。同一服务留空可沿用原密钥，切换服务地址时需要重新填写。选择「恢复服务器环境配置」可取消网页覆盖项。

#### 通过环境变量配置

默认服务地址和模型名称见 [conf/app_config.yaml](conf/app_config.yaml)。`LLM_API_KEY` 用于服务器默认模型和在线评测，`LLM_FAST_MODEL` 用于改写、分类等轻量任务。`LLM_ALLOWED_URLS` 可追加经批准的 OpenAI 兼容 HTTPS 基础地址，多个地址用英文逗号分隔。修改环境变量后重启后端。

**网页保存的配置优先于环境配置。** 命令行评测仍读取服务器配置。向量检索使用独立的 TEI 服务。

### 3. 启动样例数仓和检索服务

```bash
uv run hf download BAAI/bge-large-zh-v1.5 --local-dir docker/embedding/bge-large-zh-v1.5
docker compose --env-file .env -f docker/docker-compose.yaml up -d
docker compose --env-file .env -f docker/docker-compose.yaml ps
```

等待 [TEI 健康检查](http://127.0.0.1:8081/health) 返回 HTTP 200，并确认 MySQL、Qdrant、Elasticsearch 已就绪。MySQL 只在空数据卷执行样例初始化脚本。使用已有数据库前先核对数据和授权，避免重新导入会重建表的样例 SQL。

### 4. 初始化账号与元数据

```bash
uv run python -m app.scripts.init_prod_auth
uv run python -m app.scripts.build_meta_knowledge -c conf/meta_config.yaml
```

第一条命令创建用户表、种子账号和分析师视图，需要 MySQL 管理权限。角色授权语句只在内存中生成，不再写回仓库 SQL 文件。第二条命令构建元数据与检索索引，首次运行请等待完成。

已有完整版升级时，先在对应环境执行 `uv run python -m app.scripts.init_prod_auth --schema-only`，给用户表添加历史记录标识。轻量版的 `bash scripts/lite.sh update` 会自动执行此步骤。登录后可在侧栏底部[修改密码](docs/workspace-guide.md#修改密码)。

### 5. 启动前后端

终端一启动 API。Windows 推荐使用仓库的启动器以兼容异步 PostgreSQL 连接。

```bash
uv run python run_server.py
```

终端二从仓库根目录启动前端。

```bash
cd frontend
corepack pnpm install --frozen-lockfile
corepack pnpm dev
```

打开 [电商问数工作台](http://127.0.0.1:5173/)。后端提供 [健康检查](http://127.0.0.1:8000/healthz) 和 [交互式 API 文档](http://127.0.0.1:8000/docs)。Vite 默认将 `/api` 代理到本机 8000 端口，修改端口请参考 [frontend/.env.example](frontend/.env.example)。

### 6. 登录与第一次问数

| 账号 | 能做什么 |
| --- | --- |
| `admin` | 查看完整数据、导入订单、创建或删除其他用户、设置模型 |
| `analyst` 或自助注册账号 | 查询脱敏数据、追问、查看图表、导出结果和收藏问题 |

初次登录使用第 2 步设置的密码。未自定义时，初始化脚本的本地演示密码分别为 `admin123` 和 `analyst123`，切勿用于公开环境。开放注册时，任何新注册成员都可以使用共享分析数据和模型额度。

在「数据总览」确认时间范围，打开「使用说明 → 组合提问」，选择时间、指标和维度。点击「填入输入框」，按 Enter 发送。更多操作见[工作台指南](docs/workspace-guide.md)。

<a id="security"></a>

## 🛡️ 账号与数据边界

- 管理员删除成员时须输入**操作者自己的密码**，不能从成员列表删除当前账号。被删除账号的旧令牌不能再发起请求。浏览器历史、服务器检查点、审计记录与业务数据仍可能保留。
- 历史会话与收藏保存在当前浏览器，最多保留最近 50 个会话。换设备后不会自动同步。
- 网页密钥默认加密保存在后端用户目录 `.shopkeeper/models`。密文与主密钥位于同一目录，请限制目录及备份访问权限。可通过 `SHOPKEEPER_MODEL_DIR` 指定仓库外目录。
- 模型服务可能接收问题、上下文和查询结果。仅使用已批准的服务，远程访问启用 HTTPS，代理日志排除 `Authorization`、`X-Model-Key` 和 `X-Model-Fast-Key`。

## ✅ 测试与评测

```bash
uv run python -m pytest -q
uv run ruff check app tests
corepack pnpm --dir frontend test
corepack pnpm --dir frontend run build
```

本次账号、模型与使用说明更新后，**后端 202 项、前端 6 项测试通过**，Ruff、TypeScript 和 Vite 构建通过。模型接口测试使用模拟服务。

| 历史在线验收 | 结果 | 说明 |
| --- | ---: | --- |
| 通用问数首次运行 | 54 / 61 | 首次生成并执行 |
| 同一批 SQL 只读复核 | 57 / 61 | 复核排序、额外列与结果表达差异 |
| 剩余用例定向复测 | 4 / 4 | 仅重新生成剩余四条 |
| 业务指标专项 | 6 / 6 | 独立验证复购、退款和件单价等口径 |

以上在线数据来自此前的[评测记录](docs/agent-validation.md)。本次没有重新运行全量在线评测。复现时先配置服务端密钥，以下命令会调用模型并消耗额度。

```bash
uv run python -m app.scripts.run_eval --limit 5
uv run python -m app.scripts.run_eval
uv run python -m app.scripts.run_eval --cases evals/metric_cases.jsonl
```

## 🐳 容器化部署

完成数据库与索引初始化，构建前端静态文件，并在 `.env` 中配置生产凭据、`APP_ENV=prod`、`JWT_SECRET` 和 `SITE_ADDRESS`。生产叠加文件使用 Compose 的 `!override`，请先执行配置检查。

```bash
corepack pnpm --dir frontend run build
docker compose --env-file .env -f docker/docker-compose.yaml -f docker/docker-compose.prod.yaml config --quiet
docker compose --env-file .env -f docker/docker-compose.yaml -f docker/docker-compose.prod.yaml up -d --build
```

[生产 Compose](docker/docker-compose.prod.yaml) 添加 FastAPI 后端与 Caddy，将工作台模型设置保存到 `model_settings` 卷。多进程部署时查询缓存和导入后的缓存失效通知仅在进程内共享。需要即时一致性时关闭 `query_cache.enabled`。

<a id="api"></a>

## 🔌 接口契约

健康检查、注册开关查询、登录和开放时的注册可匿名访问。其余下表接口通过 `Authorization: Bearer <token>` 认证。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/healthz`、`/api/auth/options` | 服务状态、注册开关 |
| POST | `/api/auth/login`、`/api/auth/register` | 登录或注册分析师并获取令牌 |
| GET / POST | `/api/auth/me`、`/api/auth/refresh` | 分别获取当前身份、续签令牌 |
| POST | `/api/auth/me/password` | 提交 `current_password` 和 `new_password` 修改自己的密码。成功后所有设备需重新登录，原有会话与收藏保留 |
| GET / POST | `/api/auth/users` | 管理员查看成员、创建账号 |
| PATCH | `/api/auth/users/{username}` | 管理员验证自身密码后启用、停用成员或重置密码 |
| DELETE | `/api/auth/users/{username}` | 管理员提交目标 `account_id` 和自身密码，删除其他账号 |
| GET | `/api/models/options` | 查看可选服务和配置状态 |
| POST | `/api/models/workspace/test` | 管理员测试模型连接 |
| PUT / DELETE | `/api/models/workspace` | 管理员保存或恢复模型配置 |
| POST | `/api/query`、`/api/feedback` | 发起流式问数、提交结果反馈 |
| GET | `/api/dw/overview`、`/api/import/targets` | 查看数据概览和导入目标 |
| POST / GET | `/api/import/{target}`、`/api/import/logs` | 管理员导入文件、查看导入记录 |

向 `/api/query` 发送 JSON。继续追问时沿用 `thread_id`，切换话题时使用新值。响应类型为 `text/event-stream`。

```json
{
  "query": "2025 年各渠道的销售额是多少？按销售额降序排列。",
  "thread_id": "channel-demo-01"
}
```

## 🚧 能力边界

样例数仓覆盖订单、退款及相关维度。利润、广告回报和访问转化率需要额外的成本、投放或流量数据。图表最多展示前 20 行，筛选表格只影响当前结果与导出。重要经营判断请核对 SQL、时间范围和原始数据。

<a id="license"></a>

## 独立开发与开源许可

电商问数工作台的当前版本由 [qi-bao258](https://github.com/qi-bao258) 独立开发和维护，采用 [MIT 许可证](LICENSE) 开源。

项目沿用了 [didilili/ai-agents-from-zero](https://github.com/didilili/ai-agents-from-zero) 中「实战项目-电商问数」的部分代码，业务场景参考尚硅谷「大模型智能体掌柜问数」课程。相关版权声明见 [LICENSE](LICENSE)。

随仓库提供的 [Elasticsearch IK 中文分词插件](https://github.com/infinilabs/analysis-ik) 遵循 Apache-2.0 协议。中文向量模型 [BAAI/bge-large-zh-v1.5](https://huggingface.co/BAAI/bge-large-zh-v1.5) 需单独下载。
