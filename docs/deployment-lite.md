# 电商问数 Lite · 2 核 2G 部署

适用于 Ubuntu 22.04、Docker Compose v5、低并发演示。Lite 使用独立项目名 `shopkeeper-lite`。原有开发版和生产版仍使用原 Compose 文件。两套数据、账号、密钥和索引不会互相同步。不要在 2G 实例上同时运行完整栈与 Lite。

## 1. 在本机准备上传包

已有 `shopkeeper-lite.tar.gz` 和 `shopkeeper-lite.tar.gz.sha256` 时直接进入下一步。从源码重新生成时在项目根目录执行以下命令，需 Python 3.12+ 和 Node.js 24。

```bash
corepack pnpm --dir frontend install --frozen-lockfile
corepack pnpm --dir frontend run build
python scripts/package_lite.py
```

上传 `release/` 中的这两个文件到服务器的独立目录，避免覆盖其他项目。前端已编译，服务器不需要 Node.js。打包只包含 Lite 部署所需源码、锁文件、样例库、静态资源和说明，不包含本地配置、密钥、日志、模型权重或备份。

### 可选的离线镜像包

本次另提供 shopkeeper-lite-images-amd64.tar.gz 及同名 .sha256 文件。仅在服务器执行 uname -m 显示 x86_64 时使用。镜像包包含后端、MySQL、PostgreSQL、Qdrant、Caddy，不含业务数据卷。离线方式仍需上面的部署包。导入前检查服务器现有同名镜像标签，避免影响其他项目下次重建。

在上传目录校验并导入：

    sha256sum -c shopkeeper-lite-images-amd64.tar.gz.sha256
    docker load -i shopkeeper-lite-images-amd64.tar.gz

按第 2 步完成解压和 init。在解压目录的 .env.lite 将 LITE_IMAGE 改为 shopkeeper-lite:verified。第 3 步的 deploy 命令改为：

    LITE_PREBUILT=1 bash scripts/lite.sh deploy

离线包免去镜像拉取与现场构建，在线聊天与云端向量服务仍需可用的外网连接。服务器若为 ARM64，请使用小部署包按正常步骤构建，并先核对依赖镜像对该架构的支持。

## 2. 检查资源并初始化

以下命令在 Ubuntu 主机执行，需要具备 Docker 权限的账号、Bash、Python 3、curl、gzip、sha256sum。在线构建还需要镜像与 Python 包下载网络。

```bash
free -h
df -h /
docker compose version
docker stats --no-stream
ss -ltn
sha256sum -c shopkeeper-lite.tar.gz.sha256
tar -xzf shopkeeper-lite.tar.gz
cd shopkeeper-lite
bash scripts/lite.sh init
```

确认 18088 端口空闲，建议至少预留 1 GiB 可用内存和 8 GiB 磁盘。Swap 只用于突发峰值。构建镜像、首次建库及重建索引请避开高峰。若其他 Agent 已在运行，先评估其峰值，必要时把后端镜像在同架构主机预构建后导入。

`init` 使用独立随机值生成权限为 600 的 `.env.lite`，不会覆盖已有文件。用本机编辑器查看或修改配置。请保留随机数据库密码，不要将文件传入 Git 或发给他人。数据库口令在首次建卷后不会随配置文件自动轮换。

| 配置 | 默认与用途 |
| --- | --- |
| `AUTH_ADMIN_PASSWORD`、`AUTH_ANALYST_PASSWORD` | 首次创建 admin 和 analyst 的密码，后续使用「用户管理」管理其他成员 |
| `ALLOW_REGISTRATION` | 默认 false。开放后任何注册者都能访问共享分析数据并使用模型额度 |
| `LLM_API_KEY`、`LLM_FAST_MODEL` | 可留空。首次登录后在「模型配置」中设置主模型和轻量模型 |
| `LLM_ALLOWED_URLS` | 额外允许的 OpenAI 兼容 HTTPS 基础地址，以逗号分隔 |
| `EMBEDDING_BASE_URL`、`EMBEDDING_MODEL`、`EMBEDDING_DIMENSION` | 默认硅基流动兼容地址、BAAI/bge-large-zh-v1.5、1024 维。请确认服务商支持该模型和维度 |
| `EMBEDDING_API_KEY` | 留空使用本地词法向量，也可在管理面板单独填写。填入云端密钥会使索引构建和检索产生外部请求 |
| `DAILY_QUERY_LIMIT` | 默认每个用户名每天 20 次，按北京时间零点重置 |
| `MAX_CONCURRENT_QUERIES`、`MAX_PENDING_QUERIES` | 默认 2 个执行、5 个等待，排队超过 30 秒返回 429。与其他项目共存时建议先降到 1 和 2 |
| `LITE_BIND` | 默认 127.0.0.1:18088，仅在本机或已有反向代理后使用 |

## 3. 启动与登录

```bash
bash scripts/lite.sh deploy
bash scripts/lite.sh health
```

脚本构建后端镜像、启动 MySQL / PostgreSQL / Qdrant、创建账号与权限、构建索引，再启动单进程 FastAPI 和 Caddy。只在首次安装时用 deploy，避免重新创建已删除的种子账号。健康检查验证实际数据库连接、检查点表、取值检索和三个向量集合。`chat_configured: false` 意味着还需要填写聊天密钥。

在自己的电脑上建立 SSH 隧道，将示例主机名替换成实际 SSH 地址。

```bash
ssh -N -L 18089:127.0.0.1:18088 ubuntu@your-server
```

打开 http://127.0.0.1:18089 ，以 admin 和 `.env.lite` 中对应密码登录。进入「模型配置」，核对服务地址，填写主模型 ID 与密钥，先测试再保存。用「2025 年各渠道销售额是多少？」检查问数、SQL 和表格。详见[工作台使用说明](workspace-guide.md)。

### 云端向量与本地模式

本地模式将中文单字、相邻双字和词项映射为固定维度向量。字段取值先走 MySQL 精确匹配，再做包含匹配、BM25 排序。单字段最多同步 3000 个值，模糊候选有上限。适合小型样例库，不能保证同义词与长尾取值召回。云端模式会把字段说明、指标、样例问题和查询词发送到指定服务，启用前确认数据允许外发。

网页保存的向量设置加密保存在 state 卷。变更模型、地址、维度或元数据后，执行 `bash scripts/lite.sh reindex`。重建期间暂停服务，云端模式会消耗额度。不同模型与配置使用独立的 Lite 集合前缀，重建保留旧集合。重建失败应先排查服务、余额与维度，修正后重试。服务器环境变量不会覆盖网页已保存的密钥。切换服务商前应先备份并通过下文的命令停用旧覆盖，避免向新地址发送旧密钥。

```bash
bash scripts/lite.sh backup
docker compose --env-file .env.lite -f docker/docker-compose.lite.yaml exec -T backend python -c "from app.core.workspace_models import directory; p=directory()/'embedding.enc'; p.exists() and p.rename(p.with_suffix('.previous'))"
```

再修改 `.env.lite` 并执行 reindex。移除覆盖且清空 `EMBEDDING_API_KEY` 后会恢复本地词法模式。

## 4. 公网入口二选一

**已有深度研搜或其他网关**。保持 `LITE_DOMAIN` 为空，不另占 80/443。若网关在宿主机，使用独立子域名反代 127.0.0.1:18088。以下 Nginx 片段放在已配置 TLS 的对应 server 中。容器内的 127.0.0.1 指向自身，容器网关应使用双方共享的专用 Docker 网络与服务别名，并仅让网关访问 Lite 的 Caddy。数据库和模型密钥保持隔离。

```nginx
location / {
    proxy_pass http://127.0.0.1:18088;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_buffering off;
    proxy_read_timeout 600s;
    client_max_body_size 3m;
}
```

确认上游覆盖了外部传入的转发头后，将 `LITE_TRUSTED_PROXY` 设为 Lite Caddy 实际看到的上游代理单个地址。否则共享网关后的请求会共用 IP 限额。不要信任整个公网。

**独占域名与 80/443**。确认域名已解析、符合云平台接入要求、80 和 443 空闲且已放行，填写 `LITE_DOMAIN=sql.example.com`（换成真实域名），运行 `bash scripts/lite.sh start`。脚本叠加独立 TLS 配置，Caddy 自动管理证书，原来的 18088 映射将被替换。不要对外开放数据库、中间件和后端端口。管理 SSH 仅允许可信源。

## 5. 运维命令

```bash
bash scripts/lite.sh health
bash scripts/lite.sh backup
bash scripts/lite.sh schedule
bash scripts/lite.sh stop
bash scripts/lite.sh start
bash scripts/lite.sh reindex
bash scripts/lite.sh update
```

- `schedule` 需要 cron，给当前用户添加每日 03:17（服务器时间）的备份计划。安装后用 `crontab -l` 核对。备份可手动单独执行。
- 更新前先备份。将新包覆盖到相同目录，保留 `.env.lite` 和卷，再执行 update。脚本先备份，重新构建镜像与索引，再启动并检查。使用已导入的后端镜像时，确认其标签与 `LITE_IMAGE` 相同，然后用 `LITE_PREBUILT=1 bash scripts/lite.sh update`。首次预构建安装将 update 换成 deploy。
- `.lite-backups/` 保留最近 7 份完整备份，包含 MySQL 业务与元数据、PostgreSQL 检查点、应用状态和服务器密钥。备份目录和密钥严禁公开，另存加密异地副本。不同数据库依次备份，不构成跨库一致性快照，重要恢复点请先暂停写入。
- 恢复时在隔离的新实例验证 SHA256SUMS，使用同一版本与备份的 secrets.env 初始化新卷。暂停后端，使用 mysqldump 对应的 mysql 客户端导入 mysql.sql.gz，pg_restore 恢复 postgres.dump，state.tar.gz 解到 state 卷根目录。恢复时保留同一套密钥，执行 reindex 后核对账号、订单数和会话再切换流量。不要在现网直接覆盖数据。
- Docker 日志每个容器上限为 3 个 5 MB 文件。应用与审计日志轮转，反馈文件保留上一份。定期检查 `docker system df` 和磁盘空间。导入文件上限 2 MiB。
- 共用模型调用预算时可在「用户管理 → 今日用量」查看计数。IP 每分钟最多 120 个 API 请求，登录与注册合计每分钟 8 次，已有账号每 5 分钟最多 8 次登录尝试。测试连接和索引构建不计入每日问数额度。
- 单进程是 Lite 限流与缓存一致性的前提。并发增加时先观察 `docker stats`、响应时间、Swap 和 429 错误，不要直接增加 Worker 数量。

## 本地验收范围

全新隔离卷上完成建库、索引、权限、成员生命周期、备份、更新和健康检查。Docker 本地空闲快照合计约 550 MiB。两个角色并发问数的测试仅模拟聊天响应，使用真实数据库与流式链路。未在目标腾讯云实例压测，未验证域名签证或真实云端模型额度。
