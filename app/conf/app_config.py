"""
应用主配置

定义 conf/app_config.yaml 在程序中的结构化配置对象
项目启动后会在这里一次性完成配置文件加载和类型化转换，其他模块只需要导入 app_config
就可以按属性方式读取日志 MySQL Qdrant Embedding Elasticsearch 和 LLM 配置
"""

from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from omegaconf import OmegaConf


@dataclass
class File:
    """文件日志配置"""

    enable: bool
    level: str
    path: str
    rotation: str
    retention: str


@dataclass
class Console:
    """控制台日志配置"""

    enable: bool
    level: str


@dataclass
class LoggingConfig:
    """日志总配置"""

    file: File
    console: Console


@dataclass
class DBConfig:
    """MySQL 连接配置"""

    host: str
    port: int
    user: str
    password: str
    database: str


@dataclass
class QdrantConfig:
    """Qdrant 连接与向量维度配置"""

    host: str
    port: int
    embedding_size: int


@dataclass
class EmbeddingConfig:
    """Embedding 服务配置"""

    host: str
    port: int
    model: str


@dataclass
class ESConfig:
    """Elasticsearch 配置"""

    host: str
    port: int
    index_name: str


@dataclass
class LLMConfig:
    """大模型调用配置"""

    model_name: str
    api_key: str
    base_url: str
    # 单次请求超时秒数，防止下游模型服务无响应挂住整条链路
    timeout: float
    # 网络/限流类错误的自动重试次数，由 OpenAI SDK 内部实现指数退避
    max_retries: int
    fast_model: str = ""


@dataclass
class SqlConfig:
    """SQL 执行与修正闭环的安全配置"""

    # 单条 SQL 的执行超时秒数（validate 的 explain 与 run 共用）
    query_timeout: float
    # run 最多返回的行数，防止无 limit 大结果集拖垮服务和前端
    max_rows: int
    # validate 失败后允许的 SQL 修正次数上限，超过后进入兜底节点
    max_correct_attempts: int
    # 结果解释节点最多喂给 LLM 的行数，控制解释阶段的 token 成本
    explain_max_rows: int
    # EXPLAIN 预估扫描行数上限（0 表示不限制），防止全表扫描或笛卡尔积慢查询拖垮数仓
    max_explain_rows: int = 500000


@dataclass
class ApiConfig:
    """API 鉴权配置"""

    # 为空表示未开启鉴权（仅限本地开发）；生产必须配置
    api_key: str
    # 运行环境：dev / prod；prod 下未配置 jwt_secret 将拒绝启动（fail-closed）
    env: str
    # JWT 签名密钥；dev 未配置时用随机临时密钥（重启即失效），prod 必须显式配置
    jwt_secret: str
    # 访问令牌有效期（小时）
    jwt_expire_hours: int


@dataclass
class CheckpointConfig:
    """多轮会话持久化配置（LangGraph checkpointer）"""

    # PostgreSQL 连接串（psycopg 格式）；为空时回退进程内 InMemorySaver（仅限开发）
    url: str


@dataclass
class MemoryConfig:
    """多轮记忆配置"""

    # 改写追问时最多携带的对话轮数，防止历史无限膨胀撑爆 prompt
    history_max_turns: int


@dataclass
class QueryCacheConfig:
    """高频问数结果缓存配置"""

    enabled: bool = True
    ttl_seconds: int = 300
    max_size: int = 256
    similarity_threshold: float = 1.0


@dataclass
class AppConfig:
    """项目级总配置入口"""

    logging: LoggingConfig
    db_meta: DBConfig
    db_dw: DBConfig
    # 数仓受限角色专用连接：指向只含脱敏视图的 schema（M4 数据权限）
    db_dw_analyst: DBConfig
    # 数据导入专用写连接：与问数只读链路隔离（详见 conf/app_config.yaml 注释）
    db_dw_write: DBConfig
    qdrant: QdrantConfig
    embedding: EmbeddingConfig
    es: ESConfig
    llm: LLMConfig
    sql: SqlConfig
    api: ApiConfig
    checkpoint: CheckpointConfig
    memory: MemoryConfig
    query_cache: QueryCacheConfig = field(default_factory=QueryCacheConfig)


# 从当前文件位置回到项目根目录，再定位到 conf/app_config.yaml
project_root = Path(__file__).parents[2]
config_file = project_root / "conf" / "app_config.yaml"

# 先读取本地 .env，让 YAML 中的 ${oc.env:...} 可以解析到敏感配置
load_dotenv(project_root / ".env")

# 读取 YAML 配置内容
context = OmegaConf.load(config_file)

# 根据 AppConfig 生成结构化配置 schema
schema = OmegaConf.structured(AppConfig)

# 把配置结构和配置值合并，再转换成可以直接按属性访问的对象
app_config: AppConfig = OmegaConf.to_object(OmegaConf.merge(schema, context))

if __name__ == "__main__":
    # 简单测试：验证配置是否能正常读取
    print(app_config.es.host)
