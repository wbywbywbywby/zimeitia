from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def review_draft(state: AgentState, services: Services):
    """创建稿件审核待办，并等待人工决定。"""
    decision = interrupt({
        "review_task_id": state["pending_action"]["id"], "type": "draft_review",
        "draft_version_id": state["draft_version_id"], "check_result": state["check_result"],
    })
    require(decision.get("review_task_id") == state["pending_action"]["id"] and decision.get("draft_version_id") == state["draft_version_id"], "stale_approval", "审核决定不属于当前稿件")
    return {"review_decision": decision, "pending_action": None}


async def approve_version(state: AgentState, services: Services):
    """把通过审核的稿件标记为可制作成品。"""
    await services.manuscripts.approve(
        state["project_id"], state["draft_version_id"], state["source_set_id"], state["check_result"], state["review_decision"]
    )
    return {"approved_version_id": state["draft_version_id"], "review_decision": None}

"""工作流节点：等待并应用操作者的稿件审核决定。"""

