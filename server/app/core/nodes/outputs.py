from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def _brand_id(state: AgentState, services: Services) -> str:
    """从项目记录中取出品牌编号。"""
    return await services.projects.get_brand_id(state["project_id"])


async def build_xhs(state: AgentState, services: Services):
    """生成小红书图文成品。"""
    result = await services.xhs.build(
        state["project_id"], await _brand_id(state, services), state["brief"], state["approved_version_id"], state["check_result"]
    )
    return {"xhs_result": result}


async def build_wechat(state: AgentState, services: Services):
    """生成微信公众号文章成品。"""
    result = await services.wechat.build(
        state["project_id"], await _brand_id(state, services), state["brief"], state["approved_version_id"], state["check_result"]
    )
    return {"wechat_result": result}


async def collect_outputs(state: AgentState, services: Services):
    """汇总渠道制作结果，并判断是否需要重试。"""
    xhs = state.get("xhs_result")
    wechat = state.get("wechat_result")
    xhs_ready = bool(xhs and xhs["status"] == "ready" and xhs["source_version_id"] == state["approved_version_id"])
    wechat_ready = bool(wechat and wechat["status"] == "ready" and wechat["source_version_id"] == state["approved_version_id"])
    # 只有两种渠道都来自当前已审版本，才能进入发布预览。
    status = "all_ready" if xhs_ready and wechat_ready else "partial_ready" if xhs_ready or wechat_ready else "none_ready"
    if status == "all_ready":
        return {"generation_status": status, "pending_action": None}
    pending = await services.reviews.create_task(
        state["project_id"], "generation_retry", state["approved_version_id"], ["retry"],
        {"xhs_failed_pages": (xhs or {}).get("failed_pages", []), "xhs_ready": xhs_ready, "wechat_ready": wechat_ready},
    )
    return {"generation_status": status, "pending_action": pending}


async def await_retry(state: AgentState, services: Services):
    """暂停工作流，等待操作者决定如何处理失败成品。"""
    decision = interrupt({"review_task_id": state["pending_action"]["id"], "type": "generation_retry", "generation_status": state["generation_status"]})
    require(decision["action"] == "retry" and decision["review_task_id"] == state["pending_action"]["id"], "invalid_retry", "重试决定无效")
    return {"pending_action": None}


async def repair_outputs(state: AgentState, services: Services):
    """只重新制作失败或被选中重试的成品。"""
    updates = {}
    brand_id = await _brand_id(state, services)
    xhs = state.get("xhs_result")
    wechat = state.get("wechat_result")
    if not xhs or xhs["status"] != "ready" or xhs["source_version_id"] != state["approved_version_id"]:
        # 已成功的成品保留不动，只补做失败或版本不一致的渠道。
        previous = xhs if xhs and xhs.get("source_version_id") == state["approved_version_id"] else None
        updates["xhs_result"] = await services.xhs.build(
            state["project_id"], brand_id, state["brief"], state["approved_version_id"], state["check_result"], previous=previous
        )
    if not wechat or wechat["status"] != "ready" or wechat["source_version_id"] != state["approved_version_id"]:
        updates["wechat_result"] = await services.wechat.build(
            state["project_id"], brand_id, state["brief"], state["approved_version_id"], state["check_result"]
        )
    return updates

"""工作流节点：把已审核稿件制作成各渠道所需的成品。"""

