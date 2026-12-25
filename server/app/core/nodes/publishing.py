from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def prepare_preview(state: AgentState, services: Services):
    """把两渠道成品组成一个版本一致的发布预览。"""
    require(state["generation_status"] == "all_ready", "outputs_not_ready", "成品未全部就绪")
    release, pending = await services.publishing.prepare_release(
        state["project_id"], state["approved_version_id"], state["xhs_result"], state["wechat_result"]
    )
    return {"release_id": release["id"], "pending_action": pending}


async def review_release(state: AgentState, services: Services):
    """创建发布待办并等待操作者选择发布方式。"""
    decision = interrupt({"review_task_id": state["pending_action"]["id"], "type": "release_preview", "release_id": state["release_id"]})
    require(decision.get("release_id") == state["release_id"] and decision["action"] in {"manual", "auto"}, "stale_release", "发布决定不属于当前成品组合")
    plan, confirmation = await services.publishing.create_plan(state["project_id"], state["release_id"], decision)
    return {"publish_plan": plan, "publish_confirmation": confirmation, "pending_action": None}


async def register_publications(state: AgentState, services: Services):
    """根据确认的计划建立发布记录和后台任务。"""
    ids = await services.publishing.register(
        state["project_id"], state["release_id"], state["publish_plan"], state.get("publish_confirmation")
    )
    return {"publication_ids": ids}

"""工作流节点：准备成品预览，并等待操作者决定发布方式。"""

