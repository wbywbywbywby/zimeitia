"""
人工审稿与定稿节点。

核查节点已在暂停前创建待办。运营的决定恢复工作流后，主图按 action 分流：
supplement 补证，revise 退回改稿，approve 批准并锁定版本。
"""

from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def review_draft(state: AgentState, services: Services):
    """
    暂停工作流，等待运营审核当前稿件。

    中断时提供待办编号、稿件版本和核查结果。恢复时检查决定是否仍对应这份稿件。

    Args:
        state: 包含当前待办、稿件版本及核查结果的工作流状态。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        审核决定 review_decision 和清空的 pending_action。
    """
    # 恢复时等待节点会从头执行。待办已在核查阶段创建，避免重复登记。
    decision = interrupt({
        "review_task_id": state["pending_action"]["id"], "type": "draft_review",
        "draft_version_id": state["draft_version_id"], "check_result": state["check_result"],
    })
    require(decision.get("review_task_id") == state["pending_action"]["id"] and decision.get("draft_version_id") == state["draft_version_id"], "stale_approval", "审核决定不属于当前稿件")
    return {"review_decision": decision, "pending_action": None}


async def approve_version(state: AgentState, services: Services):
    """
    由稿件服务再次核对资料、核查结果与批准记录，确认可进入制作阶段。

    Args:
        state: 包含当前待办、稿件版本及核查结果的工作流状态。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        锁定的 approved_version_id 和清空的审核决定。
    """
    # 先保存批准结果，再把版本编号交给并行的两个渠道。
    await services.manuscripts.approve(
        state["project_id"], state["draft_version_id"], state["source_set_id"], state["check_result"], state["review_decision"]
    )
    return {"approved_version_id": state["draft_version_id"], "review_decision": None}
