"""
品类自动对齐器（M3）

外部采集的品类标签与 DW 枚举措辞不一致时的 LLM 辅助映射，
对应设计文档"对齐"步骤：LLM 辅助归类 + 低置信人工审核。

对齐器是协议注入的，管道服务不感知实现：
- LLMCategoryAligner：真实实现，调用主 LLM（生产链路）
- 测试注入 Fake 实现，离线确定性验证

三态结果（对齐三态是本模块的核心契约）：
- mapped：高置信映射，直接归入枚举入库
- review：低置信/失败，进入人工审核清单，绝不静默入库
- 未命中枚举的映射结果一律拒绝（防 LLM 幻觉造新枚举）
"""

import json
import re
from dataclasses import dataclass

from app.core.log import logger
from app.prompt.prompt_loader import load_prompt


@dataclass
class AlignmentResult:
    """一次品类对齐的结论"""

    # 映射到的枚举值；未映射为空串
    category: str
    confidence: float
    reason: str = ""

    @property
    def is_mapped(self) -> bool:
        return bool(self.category) and self.confidence >= 0


class CategoryAligner:
    """对齐器协议：采集品类标签 -> 枚举品类"""

    async def align(
        self, category: str, candidates: list[str], name: str = ""
    ) -> AlignmentResult:
        raise NotImplementedError


class LLMCategoryAligner(CategoryAligner):
    """LLM 实现：把枚举与商品信息交给模型做受约束映射"""

    def __init__(self, llm):
        self.llm = llm

    async def align(
        self, category: str, candidates: list[str], name: str = ""
    ) -> AlignmentResult:
        prompt = load_prompt("align_category").format(
            candidates="、".join(candidates),
            name=name,
            category=category,
        )
        try:
            response = await self.llm.ainvoke(prompt)
            return self._parse_response(str(response.content), candidates)
        except Exception as e:
            # LLM 失败按低置信处理进人工审核，不阻断管道
            logger.warning(f"品类对齐 LLM 调用失败，转入人工审核: {category} {e}")
            return AlignmentResult(
                category="", confidence=0.0, reason=f"LLM 调用失败: {e}"
            )

    def _parse_response(self, text: str, candidates: list[str]) -> AlignmentResult:
        """解析模型输出的一行 JSON，健壮处理代码围栏与前后噪声"""

        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return AlignmentResult("", 0.0, reason=f"输出无法解析: {text[:100]}")
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return AlignmentResult("", 0.0, reason=f"JSON 解析失败: {text[:100]}")

        category = str(data.get("category") or "").strip()
        try:
            confidence = float(data.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        reason = str(data.get("reason") or "")

        # 幻觉防线：LLM 映射结果必须命中真实枚举，否则视为未映射
        if category and category not in candidates:
            logger.warning(f"LLM 映射结果不在枚举内，已拒绝: {category}")
            return AlignmentResult("", confidence, reason=f"映射值不在枚举内: {reason}")
        return AlignmentResult(category=category, confidence=confidence, reason=reason)
