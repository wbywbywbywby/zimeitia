"""
选题节点。先生成候选批次和待办，再通过 interrupt() 等待运营选择。
换一批会回到生成节点，选定后才开始准备资料。
"""

from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def propose_topics(state: AgentState, services: Services):
    """
    根据创作要求生成一批候选选题并登记待办。

    Args:
        state: 项目要求、候选批次和当前待办等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        候选批次 topic_batch、待办 pending_action 和清空的 selected_topic_id。
    """
    return await services.topics.propose(state["project_id"], state["brief"])


async def choose_topic(state: AgentState, services: Services):
    """
    等待运营选定一题或要求换一批。

    恢复后核对待办编号，选定时再检查题目是否属于当前批次。

    Args:
        state: 项目要求、候选批次和当前待办等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        选定的题目编号或 None，同时清空当前待办。
    """
    # 中断内容提供给调用方。恢复时 interrupt() 的返回值才是人工提交的决定。
    decision = interrupt({"review_task_id": state["pending_action"]["id"], "type": "topic_selection", "batch": state["topic_batch"]})
    require(decision.get("review_task_id") == state["pending_action"]["id"], "stale_review_task", "选题待办已变化")
    if decision["action"] == "regenerate":
        return {"selected_topic_id": None, "pending_action": None}
    topic_id = decision["topic_id"]
    require(
        any(topic["id"] == topic_id for topic in state["topic_batch"]["topics"]),
        "topic_not_in_batch", "所选题目不属于当前批次",
    )
    return {"selected_topic_id": topic_id, "pending_action": None}
