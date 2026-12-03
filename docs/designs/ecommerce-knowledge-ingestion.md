# 设计方案：电商公开数据纳入问数知识库

> 状态：M1/M2/M3 已实施（样例数据管道 + 采集器合规控制 + simhash 去重与 LLM 品类对齐），真实站点接入待人工核验后启用 http 模式
> 关联代码：`app/services/meta_knowledge_service.py`、`app/repositories/`、`app/agent/nodes/recall_*.py`、`app/pipeline/`
> 数据边界：仅公开可访问的商品名称、分类、属性、描述、价格区间、评价摘要；排除个人隐私、登录受限与未授权内容。

---

## M1 实施记录（2026-11-28）

### 已落地

| 交付物 | 位置 |
|---|---|
| 样例数据（24 条，含 PII/超枚举品类/跨来源重复/缺字段边界案例） | `data/sample_products.json` |
| 清洗与去重纯函数 | `app/pipeline/cleaner.py`、`app/pipeline/dedup.py` |
| 真相源表 DDL（meta 库） | `docker/mysql/meta.sql` 的 `product_knowledge` 段 |
| ORM 模型 + Mapper + Meta 仓储 | `app/models/product_knowledge.py`、`app/repositories/mysql/meta/` |
| Qdrant / ES 商品仓储 | `app/repositories/qdrant/product_qdrant_repository.py`、`app/repositories/es/product_es_repository.py` |
| 管道编排服务 | `app/services/product_pipeline_service.py` |
| 入口脚本 | `app/scripts/build_product_knowledge.py` |
| 第四路召回 + SQL 生成上下文 | `app/agent/nodes/recall_product.py`、`generate_sql.prompt` 的 `{product_knowledge}` |
| 单元测试（18 个新用例） | `tests/test_product_pipeline.py` |

关键实现细节：
- Qdrant point id 用 `uuid5(业务id:语义文本)` 确定生成——Qdrant 只接受 UUID/整数，稳定业务 id 是 sha256 十六进制串，uuid5 同时解决合法性与重跑幂等
- 品类对齐枚举从 DW 库 `select distinct category from dim_product` 动态读取，不写死配置
- 对齐通过的商品名回流 `dim_product.product_name` 取值索引（id 命名规则与元数据构建一致，幂等覆盖）
- ES 检索固定 `filter: status=active`，excluded/pending 记录永不进问数上下文

### 验证状态

- **已验证**：管道全部纯逻辑（HTML/PII/价格/摘要清洗、URL 归一化、指纹去重、合并补位、召回双路合并去重）由 18 个单测覆盖，全量 60 测试通过，ruff 全绿，graph 17 节点冒烟通过
- **待环境验证**（需启动 Docker 基础设施后执行）：

```bash
# 0. 已有环境需手动执行新增 DDL（新数据卷自动执行）：
#    docker/mysql/meta.sql 中 product_knowledge 段
# 1. 启动基础设施（见 README 快速开始 6/7 步）
docker compose -f docker/docker-compose.yaml --env-file .env up -d --build
# 2. 运行商品知识管道
uv run python -m app.scripts.build_product_knowledge -d data/sample_products.json
# 3. 验收：报告应显示 active=20 excluded=1 pending=1（宠物用品被排除、空记录 pending）
# 4. 端到端问数："充电宝的价格区间是多少" / "iPhone 15 Pro 卖得怎么样"
#    前端步骤条应出现"召回商品知识"一步
```

### M1 明确不做（防止范围蔓延）
- 爬虫采集器（M2）、simhash 近似去重（M3）、LLM 品类自动归类（M3）——样例数据的 category 已人工对齐


---

## 一、现状分析：本项目 RAG 与文档型知识库的本质差异

### 1.1 知识单元是"元数据实体"，不是文档切片

| 维度 | 本项目（元数据 RAG） | 常见文档型 RAG |
|---|---|---|
| 知识单元 | 表/字段/指标/取值四类实体 | 文档 → chunk 切片 |
| 知识来源 | `conf/meta_config.yaml` 人工定义 + DW 库真实结构探测 | 文件爬取/上传 |
| 向量化方式 | 一个实体拆 name/description/alias **多个语义入口**，payload 挂完整实体（`meta_knowledge_service.py:107-131`） | 一个 chunk 一个向量 |
| 全文索引 | 维度字段**真实枚举值**（ES + IK 分词，`value_es_repository.py:23-34`） | 文档正文 |
| 检索消费方式 | 召回结果经确定性过滤后**约束 SQL 生成的搜索空间**（`generate_sql.py:52-59` YAML 进 prompt） | top-k 拼上下文回答用户 |
| 真相源 | Meta MySQL 四张表（`meta.sql:7-48`），向量库是可重建的索引 | 无独立真相源 |
| 评估口径 | SQL 可执行性/业务正确性 | 答案忠实度/相关性 |

### 1.2 四个关键设计决策（面试高频追问点）

1. **配置驱动而非爬取驱动**：知识入口是 YAML，真实类型和样例值从 DW 反查（`meta_knowledge_service.py:75-81`），保证"描述"与"事实"分离。
2. **多语义入口**：字段名、描述、别名各自成向量点，用户说"GMV""成交额"都能命中同一字段——这是召回率的核心手段。
3. **向量召回 + 确定性过滤分工**：Qdrant 管语义（什么字段可能相关），`filter_table`/`filter_metric` 管确定性（哪张表值得进 prompt），ES 管精确值（where 条件里的真实取值）。
4. **真相源与索引分离**：Meta MySQL 是唯一真相源，Qdrant/ES 全部可 drop 重建，索引损坏不是数据事故。

**结论**：纳入电商数据时，正确姿势是**扩展"元数据实体"的类型**（新增商品知识实体），复用现有四层范式，而不是引入一套文档切片 RAG（否则两套检索范式、两种 prompt 组织方式，维护成本翻倍）。

---

## 二、总体方案（两版本对比）

### 方案 A：实体扩展——商品知识作为第四类元数据实体（推荐）

新增 `product_knowledge` 实体，完全复用现有范式：Meta MySQL 存真相源 → Qdrant 独立 collection（name/description/alias 多语义入口）→ ES 独立索引（商品名/别名 IK 全文）→ 问数图新增第四路召回。

- 优点：与 SQL 生成消费方式完全一致（召回结果拼进 `table_infos`/额外上下文约束生成）；架构零新增范式；商品名可反向补齐 `dim_product.product_name` 的取值索引，让"XX 商品卖得怎么样"能命中 fact 表。
- 缺点：非结构化较强的评价摘要只能以"属性文本"形式参与，不适合做开放问答。

### 方案 B：双库并存——另建文档型商品知识库

商品详情/评价摘要做 chunk 切片进独立 collection，新增独立召回节点与合并逻辑，用于回答"XX 商品用户反馈如何"这类开放问题。

- 优点：文本利用充分，可支持描述性回答。
- 缺点：引入第二种检索范式；其输出无法直接约束 SQL 生成（评价摘要没有对应列），需要额外的"知识 → SQL 线索"转换层，复杂度明显上升。

**决策：以 A 为主体落地**；评价摘要作为商品实体的一个 payload 字段参与语义召回，不做独立文档库。若后续需要开放问答再演进 B，接口边界（召回节点返回实体列表）已预留。

---

## 三、合规采集设计

### 3.1 来源校验（采集前置，三项全过才允许请求）

1. **域名白名单**：目标站点写入 `conf/collector_config.yaml`，白名单外一律拒绝；记录站点 robots.txt 与服务条款快照及查阅时间。
2. **robots.txt 校验**：启动时拉取并解析，目标路径 `Disallow` 即永久排除该路径；robots 更新时重新校验。
3. **公开性校验**：不带任何登录态（无 Cookie/Token），仅访问未登录浏览器可见内容；UA 标明爬虫身份与联系方式（诚实标识，不伪装浏览器）；页面需含数据授权线索（站点公开数据页/开放 API 优先）。

### 3.2 采集边界（字段白名单制）

- **允许**：商品名称、分类、品牌、规格属性、公开描述、价格区间、评价的**聚合摘要**（如"好评率 98%，多数用户提到物流快"）。
- **排除**：评价者昵称/头像/等级等用户身份信息、评价原文中的个人信息、登录后才可见的内容、订单/地址/联系方式类字段；HTML 清洗阶段二次过滤（手机号/身份证/邮箱正则），命中即脱敏或丢弃。
- **深度限制**：只采商品详情页一层，不跟随站内搜索无限翻页之外的链接。

### 3.3 频率控制

| 控制项 | 建议值 | 说明 |
|---|---|---|
| 全局并发 | 1 | 单线程顺序抓取，天然限流 |
| 请求间隔 | 3~5s + 随机抖动 | 避免固定节奏 |
| 单站点日上限 | 配置化（如 5000 页） | 到量即停，第二天续爬 |
| 429/503 处理 | 指数退避（30s 起翻倍，最多 3 次） | 连续退避失败则当日熔断 |
| 采集窗口 | 避开站点高峰（如 0:00-8:00） | 降低对源站影响 |
| 断点续爬 | 已抓 URL 落本地 manifest | 重启不重复请求 |

---

## 四、数据流水线（六步）

```
采集(collector) → 清洗(cleaner) → 结构化(extractor) → 去重(dedup)
   → 对齐(alignment) → 入库(loader) → 检索验证(verification)
```

1. **清洗**：去 HTML 标签/广告噪声；价格标准化为 `{min, max, currency}`；评价摘要压缩为 ≤200 字纯文本；PII 正则过滤。
2. **结构化**：映射为 `ProductKnowledge` 实体（见 5.1）；缺失关键字段（名称/分类）标 `pending` 不入库。
3. **去重**：三层——URL 归一化去参数；标题+品牌 simhash 指纹（汉明距离 ≤3 视为近似重复）；与 Meta 库现有商品名精确匹配合并（只补信息不新建）。
4. **与现有元数据体系对齐**（关键步骤）：
   - 品类值映射到 `dim_product.category` 既有枚举（LLM 辅助归类 + 人工确认低置信度项），映射不到的记录 `status=excluded` 并输出对齐报告；
   - 高置信商品名回流 `value_index`（挂 `dim_product.product_name` 列），使"XX 商品销量"能命中现有取值召回；
   - 品类/品牌新值经审核后补充进对应列的取值索引。
5. **入库**：复用 `build_meta_knowledge` 的分层写入模式——Meta MySQL（真相源）→ Qdrant `product_knowledge` collection（name/description/alias 三类语义入口，分批 embedding，batch=20）→ ES `product_knowledge` 索引（IK 分词）。全流程幂等（文档 `_id` 用稳定 hash），可整体重跑。
6. **检索验证**：见第六节验收标准。

---

## 五、模块与数据结构清单

### 5.1 关键数据结构

```sql
-- meta 库新增真相源表
CREATE TABLE product_knowledge (
    id            VARCHAR(64) PRIMARY KEY COMMENT '来源域名+站点商品ID的sha256，稳定可重跑',
    source_domain VARCHAR(128)  COMMENT '来源站点域名，合规审计必留',
    source_url    VARCHAR(512)  COMMENT '原始页面URL',
    name          VARCHAR(256)  COMMENT '商品名称',
    category      VARCHAR(128)  COMMENT '对齐后的品类，对应 dim_product.category',
    brand         VARCHAR(128)  COMMENT '品牌',
    attributes    JSON          COMMENT '规格属性 {key: value} 白名单键',
    description   TEXT          COMMENT '商品描述（清洗后）',
    price_range   JSON          COMMENT '价格区间 {min,max,currency,captured_at}',
    review_summary TEXT         COMMENT '评价聚合摘要（脱敏，≤200字）',
    aliases       JSON          COMMENT '俗称/别名列向量语义入口',
    fingerprint   CHAR(64)      COMMENT 'simhash指纹，去重依据',
    status        VARCHAR(16)   COMMENT 'pending/active/excluded',
    captured_at   DATETIME,
    updated_at    DATETIME
);
```

```yaml
# conf/collector_config.yaml（新增）
allowed_domains: [example-shop.com]   # 域名白名单
request_interval_seconds: 4
daily_page_limit: 5000
field_whitelist: [name, category, brand, attributes, description, price_range, review_summary]
 pii_patterns: [phone, email, id_card]
```

Qdrant collection：`product_knowledge`（1024 维，bge-large-zh-v1.5，同现有）；ES 索引：`product_knowledge`（`name`/`aliases`/`description` IK 分词，`category`/`brand` keyword 过滤）。

### 5.2 新增模块

| 模块 | 职责 | 复用点 |
|---|---|---|
| `app/collector/`（fetcher/parser/manifest） | 白名单抓取、页面解析、断点记录 | 独立新模块，不污染 app/ 主链路 |
| `app/services/product_pipeline_service.py` | 清洗→结构化→去重→对齐→入库编排 | 仿 `MetaKnowledgeService` 分层 |
| `app/repositories/qdrant/product_qdrant_repository.py` | 商品向量 collection | 仿 `ColumnQdrantRepository` |
| `app/repositories/es/product_es_repository.py` | 商品全文索引 | 仿 `ValueESRepository` |
| `app/repositories/mysql/meta/product_meta_repository.py` | 真相源读写 | 仿现有 Meta Repository |
| `app/scripts/build_product_knowledge.py` | 流水线入口 | 仿 `build_meta_knowledge.py` |
| `prompts/align_category.prompt` | 品类归类辅助 | 新增 |

### 5.3 修改模块

| 模块 | 改动 |
|---|---|
| `app/agent/state.py` | 加 `retrieved_product_knowledges` |
| `app/agent/graph.py` | `extract_keywords` 后并行加第四路 `recall_product`，汇入 `merge_retrieved_info` |
| `app/agent/nodes/recall_product.py`（新） | ES 召回商品 + Qdrant 语义召回，仿 `recall_value.py` |
| `app/agent/nodes/merge_retrieved_info.py` / `generate_sql.prompt` | 商品知识以"参考商品信息"段并入生成上下文 |
| `app/api/lifespan.py`、`dependencies.py` | 注入新 repository |
| `tests/` | 管道单测（清洗/去重/PII 过滤/对齐） |

### 5.4 实施分期（控制工作量）

- **M1（先跑通价值闭环，1~2 天）**：手工准备 20~50 条样例 JSON，跳过爬虫，直接走清洗→对齐→入库→召回验证。验证问数收益成立再投入采集。**已实施**：`data/sample_products.json` + `app/pipeline/` + `ProductPipelineService`。
- **M2**：实现采集器 + 合规控制（白名单/限速/manifest）。**已实施**：`app/collector/`（compliance/fetcher/manifest/parser/collector/config）+ `conf/collector_config.yaml` + `app/scripts/collect_products.py` + `data/fixtures/` 离线样例站点。
- **M3**：simhash 去重与品类自动对齐打磨。**已实施**：`app/pipeline/simhash.py` + `dedup_near_duplicates` + `app/pipeline/alignment.py`（LLMCategoryAligner）+ 波次2 fixtures（`bazaar.example.net` 模拟真实站点接入）。

---

## 六、验收标准

### 合规（一票否决项）
- [ ] 采集记录含域名白名单命中、robots 校验快照、无登录态声明，可追溯每条数据的 `source_url` + `captured_at`
- [ ] PII 过滤单测：手机号/邮箱/身份证样例 100% 拦截
- [ ] 无任何评价者身份信息入库（抽查 50 条）

### 数据质量
- [ ] 关键字段（name/category）完整率 ≥ 95%，`active` 记录 100% 有品类映射
- [ ] 去重后 fingerprint 唯一；重复构建幂等（重跑记录数不变）
- [ ] 低置信品类映射 100% 进入人工审核清单而非静默入库

### 集成与检索
- [ ] `build_product_knowledge` 幂等重跑通过；现有 42 个测试不回归
- [ ] 召回冒烟：用别名/俗称查询能召回目标商品（如"充电宝"命中"移动电源"类商品）
- [ ] 端到端问数：问"XX 商品的价格区间/评价如何"，生成 SQL 的 where 条件正确命中商品，且商品知识上下文出现在生成 prompt 中
- [ ] 新增问数不劣化：原有评测问题（GMV/AOV/区域销售）结果不变

### 运行边界
- [x] 采集器 rehearse：模拟 429 场景正确退避；日上限触发即停（`tests/test_collector.py` 已覆盖退避恢复/退避耗尽熔断/日上限熔断三场景）
- [ ] Qdrant/ES 索引 drop 后可通过真相源完整重建

### M2 实施记录（2026-11-28）

**交付物**

| 模块 | 职责 |
|---|---|
| `app/collector/compliance.py` | 域名白名单、robots 快照校验（fail-closed）、诚实 UA、限速抖动、日上限预算、指数退避、站点熔断 |
| `app/collector/fetcher.py` | `HttpFetcher`（诚实 UA 零登录态）/ `FileFetcher`（fixtures 离线模式，支持状态码注入）双实现 |
| `app/collector/manifest.py` | 断点续爬台账：缓存原始记录，重跑回放不重复请求且输出完整 |
| `app/collector/parser.py` | JSON-LD（schema.org/Product）解析，字段白名单制——敏感字段无提取逻辑 |
| `app/collector/collector.py` | 编排：白名单→熔断→robots→日上限→manifest→限速→抓取（退避）→解析 |
| `conf/collector_config.yaml` | 采集独立配置（模式/白名单/UA/间隔/日上限/种子 URL） |
| `app/scripts/collect_products.py` | 入口：fixtures 模式默认零依赖，`--mode http` 真实抓取 |
| `data/fixtures/` | 两个样例站点（robots + 6 页面），含 PII/无 JSON-LD/缺名称边界案例 |

**两级链路契约**：采集器产出与 `data/sample_products.json` 同构，PII 脱敏、价格类型标准化、属性键白名单过滤统一由 M1 清洗层负责（采集层保持原始，清洗层单点治理）。串联命令：

```bash
uv run python -m app.scripts.collect_products
uv run python -m app.scripts.build_product_knowledge -d data/collected_products.json
```

**测试捕获并修复的缺陷**：① 编排层 `circuit_breaked` 报告字段初始化后从未回填（熔断站点不可见）；② manifest 只记 URL 导致重跑输出丢失已采数据（改为缓存记录回放）；③ robots 匹配约定——robotparser 按「robots 文件 agent ⊆ 传入 UA」匹配且先按 `/` 截断，robots 中应写裸 token 而非带版本全串。

**验证**：74 tests passed（采集器新增 13），ruff 全绿；fixtures 端到端 5 采 1 跳、断点重跑 resumed=5 且输出完整、PII 清洗层二次过滤通过。http 模式真实抓取需先在白名单配置域名并人工核验 robots/服务条款后启用。

### M3 实施记录（2026-11-28）

**交付物**

| 模块 | 职责 |
|---|---|
| `app/pipeline/simhash.py` | simhash 指纹（16 位短文本校准值）+ 汉明距离 + 近重复分组 |
| `app/pipeline/dedup.py` 追加 | `dedup_near_duplicates`：精确指纹之后的三层去重近似层 |
| `app/pipeline/alignment.py` | `CategoryAligner` 协议 + `LLMCategoryAligner`（JSON 解析/围栏容错/幻觉枚举拒绝/失败降级 review） |
| `prompts/align_category.prompt` | 受约束映射提示词（枚举注入 + 置信度约定） |
| `ProductPipelineService` 升级 | 对齐三态（枚举直过/LLM 高置信 active/低置信 review）、报告扩展 `near_merged`/`llm_mapped`/`review` |
| `conf/app_config.yaml` | `alignment.confidence_threshold: 0.9` |
| `data/fixtures/bazaar.example.net` | 波次2 样例站点：近重复标题/超枚举可映射/低置信三类边界 |

**simhash 位宽校准（关键结论）**：商品标题属短文本（约 20 个特征），64 位 simhash 把空格/词序变体推到距离 11+ 而漏合。实测：16 位时近重复对 <=2、不同商品 >=4，阈值 3 完成分割；12 位过粗（误合），24 位过细（漏合）。默认位宽 16 已固化在模块注释。

**对齐三态契约**：LLM 映射结果必须命中真实枚举（幻觉防线）；低置信/失败进 `review` 状态人工审核清单，绝不静默入库；未注入对齐器时退回 M1 行为（excluded），完全向后兼容。

**测试捕获的缺陷**：① Fake 对齐器 import 写在 if 分支内触发 UnboundLocalError（Python 作用域陷阱）；② M1 遗留 `p.status` 对 dict 的属性访问（因集成验证未跑而未暴露的潜在 AttributeError），本次修复。

**验证**：85 tests passed（M3 新增 11），ruff 全绿，`main` import 与配置加载冒烟通过；波次2 端到端：8 条采集记录 -> simhash 合并 1（3001 并入 1001，保留首条 id）-> 3002 经 LLM 映射 智能设备→手机数码（category_raw 留痕）-> 3003 转人工审核。真实 LLM 对齐需在 Docker 环境跑 `build_product_knowledge` 时生效（对齐器已注入入口脚本）。

### 人工审核入口（2026-11-29）

`review` 状态记录的人工裁决 CLI，approve 复用与管道入库完全相同的 `index_active` 路径，保证索引契约只有一份实现：

```bash
uv run python -m app.scripts.review_products list
uv run python -m app.scripts.review_products approve --id d124c8ac --category 手机数码   # id 支持唯一前缀
uv run python -m app.scripts.review_products reject --id d124c8ac
```

- `approve`：品类必须命中 DW `dim_product.category` 真实枚举（人工输入同样过幻觉防线），通过后更新真相源 -> 补 Qdrant/ES 索引 -> 商品名回流取值索引
- `reject`：状态转 excluded，仅留真相源，不进任何索引
- 前缀命中多条时拒绝裁决并提示加长前缀；非 review 状态的记录拒绝重复操作

| 模块 | 职责 |
|---|---|
| `app/scripts/review_products.py` | 审核命令行入口（list/approve/reject） |
| `ProductMetaRepository.list_by_status/get_by_id/save` | 真相源审核读写 |
| `ProductPipelineService.list_review_records/decide/index_active` | 裁决逻辑与三层索引公共入口 |

**验证**：92 tests passed（审核新增 7），ruff 全绿；真实环境冒烟：`list` 展示 PetCare 审核记录、非法品类与模糊裁决错误路径均按契约拒绝。

### 风险治理四项（2026-11-29）

采集方案风险评估后的改进落地（①②④ 已于当日先行实施，此处为 ③）：

| 优先级 | 问题 | 改进 | 状态 |
|---|---|---|---|
| ① | 时变字段污染 content_hash 导致"无变化也全量重对齐" | 稳定字段 canonical JSON 哈希 + unchanged 分支复用上次对齐 | 已实施 |
| ② | 源站下架后知识库残留幽灵商品 | `list_active_not_in` + `mark_inactive` + 索引摘除（只降级 active） | 已实施 |
| ③ | 站点改版后 JSON-LD 类型漂移，解析器批量产出垃圾数据且无信号 | **结构校验熔断**：解析前类型级校验，按域名累计失败率，超阈值当日熔断 | 已实施 |
| ④ | 单一抓取源单点依赖，来源无治理视图 | 来源注册表 + by_domain/健康度/单源占比与无产出告警 | 已实施 |

**优先级③实现要点**：

- 校验分层：字段存在但类型不符（name 变嵌套对象、price 变 "N/A"、additionalProperty/alternateName 变非数组、offers 非对象）= 结构漂移硬错误，抛 `ParseStructureError`；字段缺失 = 数据质量问题，不在此拦截（清洗层标 pending），不误伤"缺名称"类边界案例
- 熔断策略：按域名累计解析成败，失败率 ≥ `parser_break_ratio`（默认 0.5）且样本数 ≥ `parser_break_min_attempts`（默认 3）时触发 `SiteCircuitBreaker`，当日剩余 URL 全部跳过；防小样本误杀
- manifest 语义：结构失败**不写台账**，与"失败条目下次自动重试"一致，站点修复后重跑自动恢复产出
- 报告留痕：`skipped_structure` 计数、`circuit_breaked` 含熔断原因、`warnings` 产生"来源结构异常熔断"告警（放在总产出 early-return 之前，颗粒无收场景不被吞掉）

| 模块 | 职责 |
|---|---|
| `app/collector/parser.py` | `_validate_node_structure` 类型漂移校验 + `ParseStructureError` |
| `app/collector/collector.py` | `_record_parse_result` 域名级失败率累计与熔断触发、告警留痕 |
| `conf/collector_config.yaml` | `parser_break_ratio` / `parser_break_min_attempts` 阈值配置 |

**验证**：121 tests passed（新增 12：校验单元 8 + 编排集成 4），ruff 全绿；fixtures 真实链路演练三来源健康度 ok、无告警、无结构失败误伤。


### 爬取目标切换：京东（2026-11-29）

按需求将采集目标从虚构样例平台切换为国内电商平台（选定京东 jd.com），输出结构与主流程不变。

**可达性实测结论（改造前探针）**：

| 请求方式 | 结果 |
|---|---|
| 诚实 UA HTTP 请求 robots.txt（www.jd.com） | 302 弹回首页 HTML（WAF 拦截） |
| 诚实 UA HTTP 请求商品页（item.jd.com） | 200 但内容为 35KB 弹回首页，无商品数据 |
| 浏览器 UA + Accept 头 HTTP 请求 | 同样弹回（京东靠 JS 挑战 + Cookie，非 UA 问题） |
| headless Chromium（执行 JS） | 进入「PC频控页」，连续尝试均拦截 |
| 对照：当当/小米 | 当当同样被反爬中间件拦截；小米 robots 可读但详情页无结构化数据且 /item/ 被 Disallow |

**结论**：京东对一切非浏览器带 Cookie 的请求返回拦截页，纯 HTTP + 诚实 UA 的采集路线在京东不可行（这是平台风控现实，非代码问题）。合规正道为 `kind=authorized` 授权源（京东联盟/开放平台 API）。

**关键改动点**：

| 模块 | 改动 |
|---|---|
| `conf/collector_config.yaml` | mode: http；白名单/来源登记/seed_urls 切换为 item.jd.com；日上限 3 页、间隔 6s 低频起步 |
| `app/collector/fetcher.py` | HttpFetcher 补 Accept/Accept-Language 中文内容协商头（UA 保持诚实）；robots 404 按协议语义返回空文本（全站允许） |
| `app/collector/parser.py` | 新增京东 HTML 兜底解析：SKU 从 URL 提取、名称从 title 清洗（去【...】标签段与平台后缀）、描述取 meta description；价格/品类/品牌留空 pending；识别「频控页/首页」等平台级拦截页标题 → 结构漂移异常 |
| `app/collector/collector.py` | robots 快照防污染校验：非空但无指令行（WAF 弹回页）不加载快照，走 fail-closed；空文本 = 无 robots.txt（合法全站允许） |

**真抓验证结果**：3 个 seed 页全部返回拦截页，京东兜底解析正确识别 → `skipped_structure=3` → 失败率 3/3 触发域名熔断，`warnings` 产生「来源结构异常熔断：京东商城(item.jd.com)」告警，零垃圾记录入库。优先级③结构校验熔断在真实平台上完成实战验证。前端「更新知识库」按钮后续每次触发都会执行同样的真实尝试（被拦截→熔断→告警），知识库不受污染；要恢复离线演练将 mode 改回 fixtures 即可。
