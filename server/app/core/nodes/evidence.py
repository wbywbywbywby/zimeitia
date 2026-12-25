"""
资料准备、核查和补证节点。

资料集和稿件分别有版本编号。补证保留原稿，改稿则生成新版正文。
两条路径都会重新经过 verify_draft。
"""

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def prepare_sources(state: AgentState, services: Services):
    """
    把创作要求中的参考资料整理成第一版资料集。

    Args:
        state: 项目、稿件版本、资料集及人工决定等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        当前资料集编号 source_set_id。
    """
    source_set_id = await services.evidence.create_initial(state["project_id"], state["brief"])
    return {"source_set_id": source_set_id}


async def verify_draft(state: AgentState, services: Services):
    """
    核对当前稿件与资料版本，检查诊疗主张的证据并登记审稿待办。

    Args:
        state: 项目、稿件版本、资料集及人工决定等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        核查结果 check_result、审核待办 pending_action 和清空的旧决定。
    """
    return await services.evidence.verify(state["project_id"], state["draft_version_id"], state["source_set_id"], state["brief"])


async def update_sources(state: AgentState, services: Services):
    """
    根据补证决定创建新资料集，并把当前稿件关联到该版本。

    Args:
        state: 项目、稿件版本、资料集及人工决定等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        新资料集编号，旧核查结果、人工决定和待办清空。
    """
    decision = state["review_decision"]
    require(decision["action"] == "supplement", "invalid_review_decision", "补证节点收到无效决定")
    source_set_id = await services.evidence.supplement(state["project_id"], state["draft_version_id"], state["source_set_id"], decision["sources"])
    return {"source_set_id": source_set_id, "check_result": None, "review_decision": None, "pending_action": None}
