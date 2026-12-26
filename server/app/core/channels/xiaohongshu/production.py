"""小红书正式与模拟服务共享的规划、校验和单页渲染规则。"""

from dataclasses import dataclass
from typing import Any

from app.core.channels.xiaohongshu.planning import validate_plan
from app.infrastructure.models import LLM
from app.infrastructure.rendering import CardRenderer


@dataclass
class CardBatch:
    plan: dict[str, Any]
    errors: dict[int, str]
    reusable: dict[int, dict[str, Any]]
    brief: dict[str, Any]
    brand: dict[str, Any]
    medical: bool
    evidence_count: int

    async def render(self, renderer: CardRenderer, card: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        """一套图优先沿用本次创作指定的形象，留空时使用品牌配置。"""
        species = self.brief["species"]
        character = (
            self.brief.get("pet_appearance")
            or (self.brand.get("pet_appearances") or {}).get(species)
            or self.brand.get("pet_appearance")
        )
        hint = f"已核验依据 {self.evidence_count} 条 · 详见公众号原文" if self.evidence_count else ""
        png, metadata = await renderer.render_card(
            card, species, self.brand.get("name") or "宠物研究所",
            character=character or "", column=self.brief.get("column", ""),
            medical=self.medical, evidence_hint=hint, page_count=len(self.plan["cards"]),
        )
        return png, {**metadata, "title": card["title"], "source_excerpt": card["source_excerpt"]}


async def prepare_cards(
    llm: LLM, brief: dict[str, Any], manuscript: dict[str, Any], brand: dict[str, Any],
    check_result: dict[str, Any], previous: dict[str, Any] | None,
) -> CardBatch:
    """生图失败沿用原计划。仅校验失败时重新规划，按原页码保留成功页。"""
    if previous and previous.get("source_version_id") != check_result.get("draft_version_id"):
        previous = None
    plan = (previous or {}).get("plan")
    reusable = {asset["page_no"]: asset for asset in (previous or {}).get("images", [])}
    invalid = validate_plan(plan, manuscript, brief) if plan else set()
    if not plan or invalid:
        fresh = await llm.plan_xhs(brief, manuscript)
        if plan and reusable and len(fresh["cards"]) == len(plan["cards"]):
            # 页数一致时保持已有图片和文案对应。错误页采用新计划的同页内容。
            fresh["cards"] = [
                old if page in reusable and page not in invalid else new
                for page, (old, new) in enumerate(zip(plan["cards"], fresh["cards"]), 1)
            ]
        else:
            reusable.clear()
        plan = fresh
        invalid = validate_plan(plan, manuscript, brief)
    errors = {page: "摘要卡规划或校验失败" for page in invalid}
    medical = any(claim.get("risk") == "medical" for claim in manuscript.get("claims", []))
    return CardBatch(plan, errors, reusable, brief, brand, medical, len(check_result.get("evidence_record_ids", [])))
