from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def prepare_sources(state: AgentState, services: Services):
    """为当前稿件准备初始资料集。"""
    source_set_id = await services.evidence.create_initial(state["project_id"], state["brief"])
    return {"source_set_id": source_set_id}


async def verify_draft(state: AgentState, services: Services):
    """检查诊疗主张是否有符合要求的资料支持。"""
    return await services.evidence.verify(state["project_id"], state["draft_version_id"], state["source_set_id"], state["brief"])


async def update_sources(state: AgentState, services: Services):
    """根据操作者补充的资料建立新资料版本。"""
    decision = state["review_decision"]
    require(decision["action"] == "supplement", "invalid_review_decision", "补证节点收到无效决定")
    source_set_id = await services.evidence.supplement(state["project_id"], state["draft_version_id"], state["source_set_id"], decision["sources"])
    return {"source_set_id": source_set_id, "check_result": None, "review_decision": None, "pending_action": None}

"""工作流节点：检查稿件中的主张是否有对应资料。"""

