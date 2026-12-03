"""
采集器配置加载

采集是独立离线任务，配置与在线服务（app_config.yaml）分离，
避免采集参数变更触碰服务端配置。Omegaconf 支持 ${oc.env:...} 与热插拔，
与主配置同一套技术栈。
"""

from dataclasses import dataclass, field

from omegaconf import OmegaConf


@dataclass
class SourceConfig:
    """一个数据源的登记信息

    新增数据源（含未来接入的授权接口源）只改配置不动代码：
    - kind=crawl：网页抓取源，受白名单/robots/限速约束
    - kind=authorized：授权源（官方 API / 数据服务商），合规等级更高，
      抓取阶段同样走 seed 采集，来源标签供审计与告警使用
    """

    name: str
    domains: list = field(default_factory=list)
    kind: str = "crawl"
    enabled: bool = True


@dataclass
class CollectorConfig:
    """商品采集器的全部运行参数"""

    # fixtures=离线样例模式；http=真实网络抓取
    mode: str = "fixtures"
    fixtures_dir: str = "data/fixtures"
    # 域名白名单，白名单外一律拒绝
    allowed_domains: list = field(default_factory=list)
    # 诚实 UA，标明身份与联系方式
    user_agent: str = ""
    # 请求间隔与抖动上限（秒）
    request_interval: float = 4.0
    interval_jitter: float = 1.5
    # 单站点单次运行最大抓取页数
    daily_max_pages: int = 5000
    # 429/503 退避起始秒数与最大尝试次数
    backoff_initial: int = 30
    backoff_max_attempts: int = 3
    # 结构校验熔断（优先级③）：解析失败率达到 ratio 且样本数达到
    # min_attempts 后当日熔断该站点，防止站点改版批量产出垃圾数据
    parser_break_ratio: float = 0.5
    parser_break_min_attempts: int = 3
    # 待抓取的商品详情页入口
    seed_urls: list = field(default_factory=list)
    # 来源注册表：多数据源治理（停用/统计/告警）的元数据
    sources: list = field(default_factory=list)
    # 单一来源记录占比超过该阈值时作业告警（0-1），防止单点依赖静默恶化
    single_source_alert_ratio: float = 0.8


def load_collector_config(path: str = "conf/collector_config.yaml") -> CollectorConfig:
    """从 YAML 加载采集配置并校验必填项"""

    # schema 包一层 collector 根键，与 YAML 的顶层结构对齐
    schema = OmegaConf.structured({"collector": CollectorConfig})
    file_conf = OmegaConf.load(path)
    merged = OmegaConf.merge(schema, file_conf)

    config = OmegaConf.to_container(merged, resolve=True)
    collector = CollectorConfig(**config["collector"])

    if collector.mode not in ("fixtures", "http"):
        raise ValueError(f"未知采集模式: {collector.mode}")
    if collector.mode == "http" and not collector.allowed_domains:
        # http 模式下空白名单等于拒绝一切请求，直接拒绝启动防止误配置裸奔
        raise ValueError("http 模式必须配置 allowed_domains 域名白名单")

    sources = collector.sources or []
    # OmegaConf/直构传入的可能是 dict，统一规范化成 SourceConfig 再校验
    normalized: list[SourceConfig] = []
    for source in sources:
        if isinstance(source, dict):
            normalized.append(SourceConfig(**source))
        else:
            normalized.append(source)
    collector.sources = normalized

    # 一个域名只能归属一个来源，否则按来源统计与健康度会重复计数
    owner: dict[str, str] = {}
    for source in normalized:
        if source.kind not in ("crawl", "authorized"):
            raise ValueError(f"来源 {source.name} 的 kind 必须是 crawl 或 authorized")
        for domain in source.domains:
            if domain in owner:
                raise ValueError(
                    f"域名 {domain} 同时登记在来源 {owner[domain]} 与 "
                    f"{source.name}，一个域名只能归属一个来源"
                )
            owner[domain] = source.name
    return collector
