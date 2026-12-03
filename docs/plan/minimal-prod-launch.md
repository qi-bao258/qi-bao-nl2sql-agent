# 最小上线方案（P0）— 评审稿

> 项目：shopkeeper-agent（电商问数 NL2SQL Agent）
> 版本：v0.1 评审稿 · 2026-12-02
> 目标：以最小改动使项目具备「小团队内部生产使用」资格，不追求企业级完备性。

---

## 1. 结论先行

- **范围**：只做 5 件事——会话持久化、多 worker 部署形态、用户认证、数据权限（视图方案）、HTTPS。其余全部延后至 P1/P2。
- **工期估算**：单人 10~14 个工作日（含验证与文档）。
- **明确不做**（本次评审即确认排除）：限流与费用熔断（P1-1）、监控告警（P1-2）、CI（P1-3）、备份（P1-4）、secrets manager（P1-5）、异常归因（P2）。
- **部署目标形态**：单机 Docker Compose，不上 K8s。

## 2. 当前基线（方案起点）

| 已具备 | 证据 |
|---|---|
| 读侧安全防线 | `app/core/sql_guard.py` 白名单只读 + `dw_readonly` 账号 + EXPLAIN 预检 |
| API 门禁 | `app/api/security.py` 静态 API Key（compare_digest） |
| 结构化日志 | `app/core/log.py`：request_id 全链路 + 轮转/retention |
| 质量基建 | 175 测试全绿、ruff/tsc 全绿、61 条评测集（93.4%） |
| 数据可重复 | fixtures 生成器固定种子，7 季度 + 退款 + 渠道表 |
| 文档 | README 完整（构建/重建/评测流程） |

## 3. 目标架构

```
用户浏览器
   │ HTTPS(443)
   ▼
Caddy（TLS 终止 + 托管前端静态产物 + /api 反向代理）
   ▼
uvicorn ×2 workers（FastAPI，共享 Postgres checkpoint）
   ├─ MySQL:13306   数仓（视图账号）+ meta
   ├─ Postgres(新增) LangGraph checkpoints 会话持久化
   ├─ Qdrant / Elasticsearch / TEI embedding（复用现有容器）
   └─ LLM API（硅基流动，外部依赖）
```

---

## 4. 五项改造详单

### M1 会话持久化（必须最先做，是多 worker 的前置）

- **现状问题**：`app/agent/graph.py` 使用 `InMemorySaver`，重启丢上下文；多 worker 部署下各 worker 内存隔离，多轮对话会错乱——这是**功能正确性问题**。
- **方案**：引入 `langgraph-checkpoint-postgres`，`PostgresSaver` 替换 `InMemorySaver`；`docker/docker-compose.yaml` 新增 `postgres:16` 容器；`thread_id` 语义不变。
- **备选**：RedisSaver（更快，但引入第二套持久化中间件，且会话需要的是持久而非低延迟）——不推荐。
- **改动面**：`graph.py`（compile 参数）、compose 文件、`app/conf/app_config.yaml`（checkpoint 连接串）、约 2 个测试适配。
- **风险**：langgraph-checkpoint-postgres 与当前 langgraph 版本的兼容性需先跑通一个 spike（半天）。
- **验收标准**：①重启后端后历史 thread 的多轮追问正常；②双 worker 并发访问同一 thread 上下文一致；③原有 175 测试不回归。

### M2 部署形态（构建产物 + 多 worker）

- **现状问题**：前端跑在 `corepack pnpm dev`（Vite dev server），后端单 worker 裸 HTTP。
- **方案**：
  1. 前端 `pnpm build` 产出 `dist/`；
  2. Caddy 容器托管 `dist/` 并反代 `/api`（Caddyfile 约 10 行，自动 HTTPS）；
  3. 后端启动改为 `uvicorn main:app --workers 2`，写入 compose 的 command；
  4. compose 拆分 `docker-compose.prod.yaml`（含 restart: always、资源限制）。
- **为什么选 Caddy 而不是 Nginx**：自动申请/续期证书，配置量约为 Nginx+certbot 的 1/3，最小方案优先。
- **风险**：Vite 的 `/api` 代理逻辑需在 Caddy 等价复刻；前端 `VITE_API_KEY` 构建时注入需确认不泄露后端 Key（只作前端门禁用，后端有独立校验）。
- **验收标准**：①访问 443 看到的是构建产物；②50 并发 `/api/query` 压测无 5xx、P95 < 15s（含 LLM 时间）；③容器重启后服务自动恢复。

### M3 用户认证（静态单 Key → 用户体系）

- **现状问题**：单一静态 Key 共享 = 无法审计、无法吊销个人、泄露即全量泄露；且 `security.py` 中「未配置 Key 即放行」的开发模式在生产是隐患。
- **方案（推荐 A）**：
  - **A. 轻量 JWT**：`users` 表（用户名/密码哈希 bcrypt/角色）+ `/api/login` 签发 JWT（24h 过期）+ 前端登录页 + 后端依赖改从 JWT 取当前用户。改动集中在 `security.py`、新增 `auth_router.py`、前端一层登录态。
  - B. 每人一个静态 Key（每人一行入库，可吊销）——实现最便宜，但无过期、前端要带 Header 的方式不变。**若评审认为用户体系过重，B 是可接受的降级。**
  - C. 接企业 SSO——超出「最小」范围，仅当公司有现成 IdP 时替换 A。
- **无论选哪个**：`verify_api_key` 改为 fail-closed——生产模式（环境变量标识）下未配置凭证**拒绝启动**而非放行告警。
- **验收标准**：①每人独立凭证可登录/可吊销；②生产模式无凭证时服务拒绝启动；③未认证请求 401 且记审计日志（谁、何时、哪个接口）。

### M4 数据权限（视图方案，LLM 无感知）

- **现状问题**：任何持凭证者可查全库（含 `dim_customer` 的 PII 列）。LLM 生成的 SQL 不可预判访问范围，**权限必须落在数据库账号层，不能靠 prompt 约束**。
- **方案（视图 + 角色账号，DBA 工作为主、应用零逻辑改动）**：
  1. 数仓内按角色建视图：`v_order_analyst`（屏蔽 PII 列）、`v_order_region_<x>`（行级：只含授权地区的订单）；
  2. 每角色一个 MySQL 账号，只授权对应视图；
  3. `sql_guard.py` 白名单改为**按当前用户角色加载对应视图清单**；
  4. 用户的角色随 M3 的 JWT claims 下发，应用层选账号建连接。
- **改动面**：SQL 脚本（视图+账号）、`sql_guard.py` 白名单来源、连接管理按角色实例化 `DWMySQLRepository`。
- **关键设计点**：LLM 的 prompt 里看到的表名就是视图名，对生成 SQL 完全无感；越权由「账号根本查不到」物理保证。
- **风险**：视图会略微影响查询计划（当前数据量可忽略）；视图清单维护随角色增长需治理。
- **验收标准**：①不同角色问同一问题返回的数据范围不同；②PII 列对普通角色直接报「表不存在」；③越权尝试在审计日志可见。

### M5 HTTPS 传输安全

- **现状问题**：裸 HTTP，凭证与查询内容明文传输。
- **方案**：随 M2 由 Caddy 统一终止 TLS（自动证书 + HTTP 301 跳转）；内网部署可用自签证书 + 内部 CA。
- **验收标准**：HTTP 全部 301；TLS 扫描评级 ≥ A（Qualys SSL Labs 或等价工具）。

---

## 5. 实施顺序与依赖

```
M1 会话持久化 ──► M2 部署形态(多worker) ──► M5 HTTPS ──► 上线
                      ▲
M3 用户认证 ──────────┘（认证改动独立，可与 M1 并行）
M4 数据权限（依赖 M3 的角色概念，最后接入）
```

- 第 1 周：M1（含 spike）+ M3 并行
- 第 2 周：M2 → M4 → M5 → 全量回归（175 测试 + 61 条评测 + 手工验收清单）→ 上线

## 6. 上线前回归清单（验收总门禁）

1. `pytest` 175+ 全绿（含新增的 checkpoint/认证测试）
2. 评测集 61 条，通过率 ≥ 93%（不低于当前基线）
3. 压测：50 并发无 5xx
4. 安全：gitleaks 扫描 git 历史无真实密钥；**吊销已暴露的 2 把旧 LLM Key**
5. 手工：双 worker 下多轮对话不丢、三角色权限隔离生效、HTTPS 跳转正常
6. 回滚预案：保留上一版 compose 文件，镜像打 tag，回滚 = 改 tag 重启（≤5 分钟）

## 7. 上线后立即排期（P1，不在本方案内但要承诺时间）

| 项 | 原因 | 建议时限 |
|---|---|---|
| 限流 + LLM 预算熔断 | 每次问数 10~15 次 LLM 调用，无限流 = 费用敞口 | 上线后 1 周 |
| 监控告警（Prometheus + 关键告警） | 现在无法回答「成功率/慢在哪」 | 上线后 2 周 |
| CI 门禁 | 防协作回归 | 上线后 2 周 |
| MySQL/Qdrant 备份 + 恢复演练 | 数仓数据无备份 | 上线后 1 个月 |

## 8. 需要评审拍板的决策点

1. **认证选 A（轻量 JWT）还是降级 B（人手一把静态 Key）？** 影响约 3 个人日。
2. **数据权限粒度**：只做列级 PII 屏蔽（最省），还是列级 + 地区行级（推荐）？行级多约 2 个人日。
3. **部署目标环境**：公司内网服务器还是云主机？决定证书方案（内部 CA vs Let's Encrypt）。
4. **P1 承诺时限**是否按第 7 节写进上线决议。
5. **LLM 供应商预算上限**：建议设月度硬上限并接入告警（属 P1-1，但金额需现在定）。
