from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def propose_topics(state: AgentState, services: Services):
    """生成一批候选选题，并把候选写入工作流状态。"""
    return await services.topics.propose(state["project_id"], state["brief"])


async def choose_topic(state: AgentState, services: Services):
    """暂停工作流，等待操作者选定一个选题。"""
    decision = interrupt({"review_task_id": state["pending_action"]["id"], "type": "topic_selection", "batch": state["topic_batch"]})
    require(decision.get("review_task_id") == state["pending_action"]["id"], "stale_review_task", "选题待办已变化")
    if decision["action"] == "regenerate":
        return {"selected_topic_id": None, "pending_action": None}
    topic_id = decision["topic_id"]
    await services.topics.get_topic(topic_id, state["topic_batch"]["id"])
    return {"selected_topic_id": topic_id, "pending_action": None}

"""工作流节点：生成候选选题并等待人工选择。"""

