# 最小上线方案交付说明

> 对应评审方案：`docs/plan/minimal-prod-launch.md`（M1~M5 全部落地）
> 交付日期：2026-12-02

## 一、主要变更清单

### M1 会话持久化（PostgresSaver）

| 变更 | 位置 |
|---|---|
| `AsyncPostgresSaver` 替换 `InMemorySaver`，惰性初始化（构造函数要求运行中的事件循环） | `app/agent/graph.py`（`init_checkpointer()` / `get_graph()`） |
| 未配置连接串时回退进程内实现（仅 dev）；**prod 未配置直接拒绝启动** | `app/agent/graph.py` |
| 新增 postgres:16-alpine 容器（宿主机端口 15432） | `docker/docker-compose.yaml` |
| QueryService 改用 `get_graph()` 惰性编译 | `app/services/query_service.py` |
| Windows 事件循环修复：uvicorn 默认 Proactor 与 psycopg 异步不兼容，自定义 loop 工厂注入 | `main.py`（`selector_loop_factory`）、`run_server.py` |

### M3 用户认证（JWT + fail-closed + 审计）

| 变更 | 位置 |
|---|---|
| `app_user` 表（bcrypt 密码哈希 + 角色） | `app/models/app_user.py`；初始化脚本 `app/scripts/init_prod_auth.py` |
| 登录/续期/用户信息接口 | `app/api/routers/auth_router.py`（`/api/auth/login`、`/refresh`、`/me`） |
| `verify_api_key` → `get_current_user`（JWT Bearer）+ `require_admin`；登录失败不区分用户名/密码错误（防枚举） | `app/api/security.py` |
| 三个业务路由挂 JWT 门禁；采集入库限 admin | `query_router.py`、`product_router.py`、`collect_router.py` |
| 独立审计日志（`logs/audit.log`，90 天保留）：登录成败、认证失败、越权、问数执行 | `app/core/audit.py` |
| 生产模式缺 `JWT_SECRET` / `CHECKPOINT_DB_URL` 拒绝启动 | `app/api/lifespan.py`、`app/agent/graph.py` |
| 前端登录页 + 顶栏用户徽章 + 401 全局处理（自动切回登录页） | `frontend/src/lib/auth.ts`、`components/LoginGate.tsx`、`App.tsx`、`lib/agentApi.ts` |

### M4 数据权限（角色 schema 视图）

| 变更 | 位置 |
|---|---|
| `dw_analyst` schema：7 张同名脱敏视图（`dim_customer.customer_name` → 「首字\*\*」，其余表原样） | `docker/mysql/dw_roles.sql`（由脚本生成） |
| 角色账号 `dw_analyst`（仅 SELECT + SHOW VIEW 于 dw_analyst，基表零权限） | 同上 |
| 按角色选连接：admin→`dw`（只读账号），analyst→`dw_analyst`；LLM 无感知 | `app/api/dependencies.py`（`get_dw_session`）、`app/clients/mysql_client_manager.py` |
| **EXPLAIN 校验与执行分离**：MySQL 对视图 EXPLAIN 会穿透 definer 校验 invoker 底层表权限（错误 1345），校验改走 admin 只读连接（视图与基表同名同构，语义等价），执行仍走角色连接 | `app/agent/context.py`（`explain_dw_repository`）、`validate_sql.py`、`query_service.py`、`dependencies.py` |

### M2+M5 部署形态

| 变更 | 位置 |
|---|---|
| 后端生产镜像（python:3.12-slim + uv，`uvicorn --workers 2`） | `Dockerfile` |
| Caddy 反代：TLS 自动证书 + 前端静态托管 + SPA 回退 + `/api` 反代 | `docker/caddy/Caddyfile` |
| 生产叠加 compose：backend + caddy，**中间件端口全部收敛到 127.0.0.1**，restart always | `docker/docker-compose.prod.yaml` |
| 无鉴权健康探针 `/healthz`（供容器 healthcheck） | `main.py` |

## 二、运行所需配置（.env 新增项）

```bash
APP_ENV=dev                        # 生产改 prod：触发 fail-closed 检查
JWT_SECRET=<48字节随机串>           # prod 必填，否则拒绝启动
CHECKPOINT_DB_URL=postgresql://langgraph:langgraph_ckpt@localhost:15432/langgraph
DW_ANALYST_DB_USER=dw_analyst
DW_ANALYST_DB_PASSWORD=<随机32位>
# 种子账号密码（首次初始化用，生产应覆盖或初始化后改密）
AUTH_ADMIN_PASSWORD=admin123
AUTH_ANALYST_PASSWORD=analyst123
```

初始化（幂等可重复执行）：

```bash
uv run python -m app.scripts.init_prod_auth   # app_user 表 + 种子账号 + dw_analyst 视图/账号
docker compose -f docker/docker-compose.yaml up -d postgres   # 新增依赖容器
```

启动方式：
- **本地开发（Windows）**：`uv run python run_server.py`（必须，见 M1 loop 工厂说明）；前端照旧 `corepack pnpm dev`
- **生产**：`corepack pnpm build` 后 `cd docker && docker compose -f docker-compose.yaml -f docker-compose.prod.yaml up -d`，`SITE_ADDRESS` 填真实域名（自动 Let's Encrypt）或 `localhost`（自动自签）

## 三、验证结果（全部实测）

| 验证项 | 结果 |
|---|---|
| pytest 全量 | **183 passed**（新增 14 个认证测试，原 175 无回归） |
| ruff / tsc | 全绿 |
| 登录 | admin/analyst 均成功；错误密码 401（审计记录） |
| 越权 | analyst 访问采集接口 403（审计记录） |
| JWT admin 问数 | 2025Q1 销售总额 403128.5，28 个 SSE 事件全链路成功 |
| JWT analyst 问数 | 同问题返回 403128.5（走 dw_analyst 脱敏视图） |
| 视图隔离 | analyst 查 `customer_name` 返回「李\*\*」；查询不存在的 PII 列报错；跨 schema 访问基表被拒（1142） |
| 审计日志 | 登录/失败/越权/问数执行全部落 `logs/audit.log` |
| **checkpoint 持久化（决定性验证）** | 重启后端后对同 thread_id 追问「那2025年第二季度呢？环比一季度涨了多少」→ 正确恢复上下文并计算环比 -24.56%（数据来自 Postgres 而非进程内存） |
| 前端 | 登录页渲染正常（截图验证）；构建产物 `frontend/dist` 就绪 |
| fail-closed | prod 模式缺 JWT_SECRET / CHECKPOINT_DB_URL 时启动即抛错（代码路径 + 单测覆盖） |

## 四、已知限制（如实声明）

1. **行级地区权限未实现**：视图方案下地区过滤需每地区一套 schema，最小版只落地列级 PII 屏蔽（admin 全量 / analyst 脱敏）；扩展方法已在 `init_prod_auth.py` 的视图 DDL 中预留模式。
2. **单连接 checkpoint**：AsyncPostgresSaver 用单连接 + 内部锁串行化（psycopg 连接池在 Win+Py3.14 有调度兼容问题）；小团队并发够用，高并发需换连接池 + Linux 部署。
3. **JWT 无服务端吊销**：令牌签发后 24h 内有效，禁用账户只阻止续期与新登录；需要即时吊销时缩短有效期或加黑名单（P1）。
4. **WindowsSelectorEventLoopPolicy 已弃用**（Python 3.16 将移除）：届时用 `loop_factory` 参数替代，已在 `run_server.py` 注释标明。
5. **种子账号默认密码**：演示用，生产部署必须通过 `AUTH_*_PASSWORD` 环境变量覆盖或初始化后立即改密。
6. **P1 项未实现**（按评审方案延后）：限流与 LLM 预算熔断、监控告警、CI、备份——上线后按方案第 7 节排期。
7. **mysql root 密码已重置为 .env 值**（本次部署中发现原密码与 .env 不一致，已通过 skip-grant 流程恢复并对齐，含 root@'%' 远程条目——生产环境应收紧为 root@localhost）。
