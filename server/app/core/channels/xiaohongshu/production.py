"""小红书规划、校验和单页渲染规则。"""

from typing import Any

from app.core import prompts
from app.core.channels.xiaohongshu.planning import local_plan, normalize_plan, plan_failure_reasons
from app.infrastructure.models import LocalLLM, OpenAICompatibleLLM
from app.infrastructure.rendering import RenderError


def render_options(brief, brand, manuscript, check_result, page_count) -> dict[str, Any]:
    """一套图优先沿用本次创作指定的形象，留空时使用品牌配置。"""
    species = brief["species"]
    character = (
        brief.get("pet_appearance")
        or (brand.get("pet_appearances") or {}).get(species)
        or brand.get("pet_appearance")
        or ""
    )
    evidence_count = len(check_result.get("evidence_record_ids", []))
    return {
        "species": species, "project_label": brand.get("name") or "宠物研究所", "character": character,
        "medical": any(claim.get("risk") == "medical" for claim in manuscript.get("claims", [])),
        "evidence_hint": f"已核验依据 {evidence_count} 条 · 详见公众号原文" if evidence_count else "",
        "page_count": page_count,
    }


async def plan_xhs(
    llm: LocalLLM | OpenAICompatibleLLM, brief: dict[str, Any], manuscript: dict[str, Any],
) -> dict[str, Any]:
    """离线时直接使用模板。外部模型的方案未通过校验时，按失败页修复一次。"""
    if isinstance(llm, LocalLLM):
        return local_plan(brief, manuscript)

    payload = {"brief": brief, "manuscript": manuscript}
    plan = normalize_plan(await llm.generate_json(prompts.PLAN_XHS, payload), manuscript, brief)
    reasons = plan_failure_reasons(plan, manuscript, brief)
    if not reasons:
        return {**plan, "planning_source": llm.source}

    repair = {
        **payload, "invalid_plan": plan, "failed_pages": sorted(reasons),
        "failure_reasons": {str(page): errors for page, errors in reasons.items()},
    }
    plan = normalize_plan(await llm.generate_json(prompts.REPAIR_XHS, repair), manuscript, brief)
    if not plan_failure_reasons(plan, manuscript, brief):
        return {**plan, "planning_source": f"{llm.source}_repaired"}
    return {**local_plan(brief, manuscript), "planning_source": "local_fallback"}


async def prepare_cards(
    llm: LocalLLM | OpenAICompatibleLLM, brief: dict[str, Any], manuscript: dict[str, Any],
    approved_version_id: str, previous: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[int, str], dict[int, dict[str, Any]]]:
    """生图失败沿用原计划。文案校验失败时重新规划，按原页码保留图文合格的页面。"""
    if not previous or previous["source_version_id"] != approved_version_id:
        previous = {}
    plan = previous.get("plan")
    reasons = plan_failure_reasons(plan, manuscript, brief) if plan is not None else {}
    assets = previous.get("images", [])
    for page, reason in (previous.get("error") or {}).get("reasons", {}).items():
        if reason in RenderError.COPY_ERRORS or reason == "文字溢出":
            reasons.setdefault(int(page), []).append(reason)
    changed = set(reasons)
    if plan is None or reasons:
        fresh = await plan_xhs(llm, brief, manuscript)
        cards = fresh.get("cards")
        old_cards = plan.get("cards") if plan is not None else None
        if isinstance(old_cards, list) and isinstance(cards, list) and len(cards) == len(old_cards):
            # 页数一致时保留通过校验的文案和对应图片。错误页采用新计划的同页内容。
            fresh = {**fresh, "cards": [
                card if page in reasons else old for page, (old, card) in enumerate(zip(old_cards, cards), 1)
            ]}
        else:
            assets = []
        plan = fresh
        reasons = plan_failure_reasons(plan, manuscript, brief)
    reusable = {asset["page_no"]: asset for asset in assets
                if asset["status"] == "ready" and asset["page_no"] not in changed and asset["page_no"] not in reasons}
    errors = {page: "；".join(details) for page, details in reasons.items()}
    return plan, errors, reusable
