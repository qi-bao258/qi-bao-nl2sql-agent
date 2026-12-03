"""
商品知识管道服务

商品数据入库编排：清洗 -> 结构化 -> 去重（精确+simhash近似）-> 品类对齐 -> 分层入库。
输入可以是本地 JSON 样例数据或 M2 采集器的产物（结构一致）。

分层入库与 MetaKnowledgeService 保持同一套范式：
- Meta MySQL：真相源，唯一持久化的事实
- Qdrant product_knowledge_collection：name/description/alias 三类语义入口
- ES product_knowledge_index：商品名与别名 IK 全文检索
- 回流：对齐通过的商品名写进 dim_product.product_name 的取值索引，
  让"XX 商品卖得怎么样"能命中现有字段取值召回链路

品类对齐（M3）支持注入 CategoryAligner：枚举直过的记录不调 LLM；
措辞不一致的记录走 LLM 映射，高置信自动归入，低置信进人工审核清单。

增量更新（本次新增两层，均不改变对齐与入库语义）：
- 内容哈希跳过：清洗后 content_hash 与库内一致的记录复用上次对齐结论，
  跳过 LLM 调用；品类措辞或任何内容字段变化都会触发重新对齐
- 下架标记：本次抓取未出现的 active 商品标记 inactive 并从
  Qdrant/ES/取值索引摘除，防止知识库召回已不存在的产品
"""

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from langchain_huggingface import HuggingFaceEndpointEmbeddings

from app.conf.app_config import app_config
from app.core.log import logger
from app.entities.product_knowledge import ProductKnowledge
from app.entities.value_info import ValueInfo
from app.pipeline.alignment import AlignmentResult, CategoryAligner
from app.pipeline.cleaner import (
    clean_description,
    compress_review_summary,
    normalize_price_range,
)
from app.pipeline.dedup import (
    compute_content_hash,
    compute_fingerprint,
    dedup_near_duplicates,
    dedup_records,
    normalize_url,
)
from app.repositories.es.product_es_repository import ProductESRepository
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.product_meta_repository import ProductMetaRepository
from app.repositories.qdrant.product_qdrant_repository import ProductQdrantRepository

# 属性键白名单：只允许这些键进入知识库，防止采集面外数据混入
ATTRIBUTE_KEY_WHITELIST = {
    "容量",
    "快充",
    "接口",
    "屏幕",
    "电池",
    "存储",
    "类型",
    "降噪",
    "续航",
    "芯片",
    "匹数",
    "能效",
    "内胆",
    "功能",
    "吸力",
    "重量",
    "用途",
    "鞋底",
    "材质",
    "季节",
    "版型",
    "含绒量",
    "填充",
    "系列",
    "风格",
    "规格",
    "口味",
    "含糖",
    "成分",
    "场景",
    "工艺",
    "烟点",
    "原料",
    "适用",
    "蛋白",
    "机身材质",
    "品牌",
}

# 品类对齐目标：dim_product.category 的真实枚举从 DW 库动态读取
_PRODUCT_NAME_COLUMN_ID = "dim_product.product_name"


class ProductPipelineService:
    """编排商品知识入库全流程"""

    def __init__(
        self,
        product_meta_repository: ProductMetaRepository,
        dw_mysql_repository: DWMySQLRepository,
        product_qdrant_repository: ProductQdrantRepository,
        value_es_repository: ValueESRepository,
        product_es_repository: ProductESRepository,
        embedding_client: HuggingFaceEndpointEmbeddings,
        category_aligner: CategoryAligner | None = None,
    ):
        self.product_meta_repository = product_meta_repository
        self.dw_mysql_repository = dw_mysql_repository
        self.product_qdrant_repository = product_qdrant_repository
        self.value_es_repository = value_es_repository
        self.product_es_repository = product_es_repository
        self.embedding_client = embedding_client
        # M3 品类自动对齐器：None 时退回 M1 行为（枚举不匹配即 excluded）
        self.category_aligner = category_aligner

    async def run(self, sample_data_path: Path) -> dict:
        """执行完整管道并返回统计报告"""

        raw_records = self._load_records(sample_data_path)
        logger.info(f"加载原始商品记录 {len(raw_records)} 条")

        cleaned = self._clean_and_structure(raw_records)
        deduped, merged_count = dedup_records(cleaned)
        # M3 近似层：标题措辞有差异但指向同一商品的记录经 simhash 合并
        deduped, near_merged = dedup_near_duplicates(deduped)

        # 增量层①：内容哈希未变的记录标记 unchanged，对齐阶段复用上次结果
        existing_map = await self._load_existing(deduped)
        self._mark_unchanged(deduped, existing_map)

        aligned, category_enum = await self._align_categories(deduped)

        active = [p for p in aligned if p["status"] == "active"]
        excluded = [p for p in aligned if p["status"] == "excluded"]
        pending = [p for p in aligned if p["status"] == "pending"]
        review = [p for p in aligned if p["status"] == "review"]

        # 分层入库：真相源先行，索引只放对齐通过的记录
        # meta 仓储契约是业务实体，dict 在这里统一转换
        await self.product_meta_repository.upsert_product_knowledges(
            [self._to_entity(record) for record in aligned]
        )
        await self.index_active([self._to_entity(record) for record in active])

        # 增量层②：本次抓取未出现的 active 商品下架，并从三层索引摘除
        deactivated = await self._deactivate_stale(
            [record["id"] for record in deduped if record.get("id")]
        )

        report = {
            "total": len(raw_records),
            "merged": merged_count,
            "near_merged": near_merged,
            "active": len(active),
            "excluded": len(excluded),
            "pending": len(pending),
            "unchanged": sum(1 for p in aligned if p.get("unchanged")),
            "deactivated": [p.name for p in deactivated],
            "review": [p["name"] for p in review],
            "llm_mapped": [
                {
                    "name": p["name"],
                    "from": p.get("category_raw", ""),
                    "to": p["category"],
                    "confidence": p.get("alignment", {}).get("confidence"),
                }
                for p in active
                if p.get("alignment")
            ],
            "categories": sorted(category_enum),
            "excluded_names": [p["name"] for p in excluded],
        }
        logger.info(f"商品知识管道完成：{report}")
        return report

    async def _load_existing(self, records: list[dict]) -> dict[str, object]:
        """按 id 批量加载库内已有记录，增量比对用

        离线测试会传 None 仓储，此时返回空 map 走全量对齐路径。
        """

        if self.product_meta_repository is None:
            return {}
        ids = [record["id"] for record in records if record.get("id")]
        entities = await self.product_meta_repository.get_by_ids(ids)
        return {entity.id: entity for entity in entities}

    def _mark_unchanged(self, records: list[dict], existing_map: dict[str, object]):
        """内容哈希未变的记录打上 unchanged 标记并携带上次状态

        哈希覆盖全部业务内容字段且排除时变字段（见 compute_content_hash），
        未变化意味着上次的对齐结论（品类映射/审核状态）仍然有效，
        对齐阶段可据此跳过 LLM 调用。
        """

        for record in records:
            rid = record.get("id")
            if not rid:
                continue
            prev = existing_map.get(rid)
            if prev is None or not getattr(prev, "content_hash", ""):
                continue
            if prev.content_hash != record.get("content_hash"):
                logger.info(f"商品内容变化，本次重新对齐: {record.get('name')}")
                continue
            record["unchanged"] = True
            record["prev_status"] = prev.status
            record["prev_category"] = prev.category

    async def _deactivate_stale(self, seen_ids: list[str]) -> list:
        """把本次抓取未出现的 active 商品标记 inactive 并摘除三层索引

        只降级 active：review 是人工决策队列不被采集行为改写，
        excluded/pending 本来就不在索引里。seen_ids 为空时跳过——
        空抓取更可能是采集故障而不是全站下架，宁可不更新。
        """

        if self.product_meta_repository is None:
            return []
        if not seen_ids:
            logger.warning("本次抓取没有任何记录，跳过下架标记以防误清空")
            return []

        stale = await self.product_meta_repository.list_active_not_in(seen_ids)
        if not stale:
            return []

        now = datetime.now(timezone.utc).isoformat()
        await self.product_meta_repository.mark_inactive(
            [entity.id for entity in stale], now
        )
        # 索引摘除：真相源是 meta，索引与它保持一致
        stale_ids = [entity.id for entity in stale]
        await self.product_qdrant_repository.delete_by_product_ids(stale_ids)
        await self.product_es_repository.delete_by_ids(stale_ids)
        value_ids = [
            f"{_PRODUCT_NAME_COLUMN_ID}.{entity.name}"
            for entity in stale
            if entity.name
        ]
        if value_ids:
            await self.value_es_repository.delete_by_ids(value_ids)
        logger.info(f"下架商品 {len(stale)} 条并摘除索引: {[e.name for e in stale]}")
        return stale

    def _load_records(self, path: Path) -> list[dict]:
        """加载样例 JSON，结构与未来采集器输出保持一致"""

        data = json.loads(path.read_text(encoding="utf-8"))
        records = data.get("products", [])
        for record in records:
            # 统一在入口处补齐 id 与 URL 归一化，后续步骤只面对规整记录
            record["source_url"] = normalize_url(record.get("source_url", ""))
            if not record.get("id"):
                raw_id = f"{record.get('source_domain', '')}.{record.get('source_product_id', '')}"
                record["id"] = (
                    hashlib.sha256(raw_id.encode("utf-8")).hexdigest()
                    if raw_id != "."
                    else ""
                )
        return records

    def _clean_and_structure(self, raw_records: list[dict]) -> list[dict]:
        """清洗并结构化：缺 name 或 category 的记录标记为 pending 不再流转"""

        cleaned: list[dict] = []
        now = datetime.now(timezone.utc).isoformat()
        for record in raw_records:
            name = clean_description(record.get("name", ""))
            category = (record.get("category") or "").strip()
            if not name or not category:
                record["status"] = "pending"
                record["content_hash"] = compute_content_hash(record)
                record["updated_at"] = now
                cleaned.append(record)
                continue

            record["name"] = name
            record["category"] = category
            record["brand"] = clean_description(record.get("brand", ""))
            record["description"] = clean_description(record.get("description", ""))
            record["review_summary"] = compress_review_summary(
                clean_description(record.get("review_summary", ""))
            )
            record["price_range"] = normalize_price_range(
                record.get("price_range") or {}, record.get("captured_at", "")
            )
            # 属性键白名单过滤：键不在名单内的键值对整体丢弃
            record["attributes"] = {
                k: v
                for k, v in (record.get("attributes") or {}).items()
                if k in ATTRIBUTE_KEY_WHITELIST
            }
            record["aliases"] = [
                alias.strip()
                for alias in (record.get("aliases") or [])
                if alias and alias.strip()
            ]
            record["fingerprint"] = compute_fingerprint(record.get("brand", ""), name)
            record["content_hash"] = compute_content_hash(record)
            record["updated_at"] = now
            cleaned.append(record)
        return cleaned

    async def _align_categories(
        self, records: list[dict]
    ) -> tuple[list[dict], set[str]]:
        """品类对齐三态（M3）：

        1. 命中枚举 -> active（零成本直过）
        2. 未命中且有对齐器 -> LLM 映射：高置信改写 category 后 active，
           低置信标 review 进人工审核清单
        3. 未命中且无对齐器（或映射拒绝）-> excluded

        枚举来自数仓而不是配置文件，保证知识库口径与可查询的数据一致。
        LLM 映射结果不在枚举内时对齐器会返回未映射，幻觉枚举进不了库。
        """

        category_enum = set(
            await self.dw_mysql_repository.get_column_values(
                "dim_product", "category", 1000
            )
        )
        candidates = sorted(category_enum)
        threshold = app_config.alignment.confidence_threshold
        aligned: list[dict] = []
        for record in records:
            if record.get("status") == "pending":
                aligned.append(record)
                continue
            if record.get("category") in category_enum:
                record["status"] = "active"
                aligned.append(record)
                continue

            # 增量复用：内容未变化的记录不调 LLM，直接采信上次结论
            if record.get("unchanged"):
                prev_status = record.get("prev_status", "pending")
                prev_category = record.get("prev_category", "")
                if prev_category in category_enum and prev_status in (
                    "active",
                    "inactive",
                ):
                    # 复用上次映射（inactive 重新出现视为恢复上架）
                    record["category_raw"] = record.get("category", "")
                    record["category"] = prev_category
                    record["alignment"] = {
                        "confidence": 1.0,
                        "reason": "内容未变化，复用上次对齐结果",
                    }
                    record["status"] = "active"
                    logger.info(
                        f"内容未变化，复用对齐结果: {record.get('name')} "
                        f"-> {prev_category}"
                    )
                elif prev_status == "active":
                    # 上次映射品类已不在当前枚举（枚举收缩），转人工复核
                    record["status"] = "review"
                    record["alignment"] = {
                        "confidence": 0.0,
                        "reason": "上次对齐品类已不在当前 DW 枚举内，需人工复核",
                    }
                    logger.warning(
                        f"存量映射品类已不在枚举内，转人工审核: {record.get('name')} "
                        f"prev_category={prev_category}"
                    )
                else:
                    # review/excluded/inactive 原样保留，等待人工或下次变化
                    record["status"] = prev_status
                aligned.append(record)
                continue

            if self.category_aligner is None:
                record["status"] = "excluded"
                logger.warning(
                    f"品类无法对齐（未配置对齐器），已排除: {record.get('name')} "
                    f"category={record.get('category')}"
                )
                aligned.append(record)
                continue

            result: AlignmentResult = await self.category_aligner.align(
                record.get("category", ""), candidates, record.get("name", "")
            )
            if result.category and result.confidence >= threshold:
                # 高置信映射：保留原始标签供审计，改写为枚举值入库
                record["category_raw"] = record.get("category", "")
                record["category"] = result.category
                record["alignment"] = {
                    "confidence": result.confidence,
                    "reason": result.reason,
                }
                record["status"] = "active"
                logger.info(
                    f"品类经 LLM 对齐: {record.get('name')} "
                    f"{record['category_raw']} -> {result.category} "
                    f"(置信度 {result.confidence})"
                )
            else:
                # 低置信或映射失败：人工审核清单，绝不静默入库
                record["status"] = "review"
                record["alignment"] = {
                    "confidence": result.confidence,
                    "reason": result.reason,
                }
                logger.warning(
                    f"品类对齐低置信，转人工审核: {record.get('name')} "
                    f"category={record.get('category')} "
                    f"置信度={result.confidence} 原因={result.reason}"
                )
            aligned.append(record)
        return aligned, category_enum

    async def index_active(self, entities: list[ProductKnowledge]):
        """把对齐通过的商品写入三层索引（Qdrant/ES/取值回流）

        管道入库与人工审核放行共用同一入口，保证索引契约只有一份实现。
        """

        await self.product_qdrant_repository.ensure_collection()
        await self._save_active_to_qdrant(entities)
        await self.product_es_repository.ensure_index()
        await self.product_es_repository.index(entities)
        await self._backfill_product_name_values(entities)

    async def list_review_records(self) -> list[ProductKnowledge]:
        """列出待人工审核的商品知识记录"""

        return await self.product_meta_repository.list_by_status("review")

    async def decide(
        self, product_id: str, approved: bool, category: str | None = None
    ) -> ProductKnowledge | None:
        """人工审核裁决：放行（指定合法品类并补索引）或排除

        放行的品类必须命中 DW 数仓 dim_product.category 的真实枚举，
        否则拒绝——人工输入同样不允许制造知识库与数仓的口径偏差。
        记录不存在返回 None；状态不是 review 时拒绝操作。
        """

        entity = await self.product_meta_repository.get_by_id(product_id)
        if entity is None:
            return None
        if entity.status != "review":
            raise ValueError(
                f"记录 {product_id[:12]}... 状态为 {entity.status}，仅 review 状态可裁决"
            )

        if approved:
            category_enum = set(
                await self.dw_mysql_repository.get_column_values(
                    "dim_product", "category", 1000
                )
            )
            if not category or category not in category_enum:
                raise ValueError(
                    f"品类必须是 DW 枚举之一 {sorted(category_enum)}，收到: {category}"
                )

            entity.category = category
            entity.status = "active"
            entity.updated_at = datetime.now(timezone.utc).isoformat()
            await self.product_meta_repository.save(entity)
            await self.index_active([entity])
            logger.info(
                f"人工审核放行: {entity.name} -> {category}，已补三层索引与取值回流"
            )
        else:
            entity.status = "excluded"
            entity.updated_at = datetime.now(timezone.utc).isoformat()
            await self.product_meta_repository.save(entity)
            logger.info(f"人工审核排除: {entity.name}（{entity.category}）")
        return entity

    async def _save_active_to_qdrant(self, entities: list[ProductKnowledge]):
        """把对齐通过的商品写入向量集合，一个商品拆多类语义入口"""

        points: list[dict] = []
        for entity in entities:
            payload = entity.__dict__
            # 与字段/指标一致：名称 描述 别名各自成为独立语义入口
            for embedding_text in [entity.name, entity.description] + entity.aliases:
                if not embedding_text:
                    continue
                # Qdrant 的 point id 只接受 UUID 或整数，稳定业务 id 是 sha256
                # 十六进制串，因此用 uuid5 从 (业务id, 语义文本) 确定生成 UUID：
                # 重跑时同点覆盖而不是新增，比现有 uuid4 方案多一层幂等保证
                point_id = str(
                    uuid.uuid5(uuid.NAMESPACE_URL, f"{entity.id}:{embedding_text}")
                )
                points.append(
                    {
                        "id": point_id,
                        "embedding_text": embedding_text,
                        "payload": payload,
                    }
                )

        if not points:
            return
        embeddings = await self._embed_texts([p["embedding_text"] for p in points])
        await self.product_qdrant_repository.upsert(
            [p["id"] for p in points], embeddings, [p["payload"] for p in points]
        )

    async def _backfill_product_name_values(self, entities: list[ProductKnowledge]):
        """把对齐通过的商品名回流 dim_product.product_name 取值索引

        取值 id 与元数据构建脚本保持同一命名规则，重复回流时按 id 覆盖，
        幂等且不产生重复文档。
        """
        value_infos = [
            ValueInfo(
                id=f"{_PRODUCT_NAME_COLUMN_ID}.{entity.name}",
                value=entity.name,
                column_id=_PRODUCT_NAME_COLUMN_ID,
            )
            for entity in entities
            if entity.name
        ]
        if value_infos:
            await self.value_es_repository.index(value_infos)
            logger.info(f"回流商品名 {len(value_infos)} 条到 {_PRODUCT_NAME_COLUMN_ID}")

    async def _embed_texts(self, texts: list[str]) -> list[list[float]]:
        """分批调用 Embedding 服务，控制单次请求大小"""
        embeddings: list[list[float]] = []
        batch_size = 20
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            embeddings.extend(await self.embedding_client.aembed_documents(batch))
        return embeddings

    @staticmethod
    def _to_entity(record: dict) -> ProductKnowledge:
        """规整记录转业务实体，datetime 统一为 ISO 字符串"""

        return ProductKnowledge(
            id=record["id"],
            source_domain=record.get("source_domain", ""),
            source_url=record.get("source_url", ""),
            name=record.get("name", ""),
            category=record.get("category", ""),
            brand=record.get("brand", ""),
            attributes=record.get("attributes") or {},
            description=record.get("description", ""),
            price_range=record.get("price_range") or {},
            review_summary=record.get("review_summary", ""),
            aliases=record.get("aliases") or [],
            fingerprint=record.get("fingerprint", ""),
            content_hash=record.get("content_hash", ""),
            status=record.get("status", "pending"),
            captured_at=record.get("captured_at", ""),
            updated_at=record.get("updated_at", ""),
        )
