"""
初稿和改稿节点。

按已选题目、资料集和审核意见调用稿件服务。写入数据库后向图返回版本编号。
"""

from app.core.services.container import Services
from app.core.state import AgentState


async def write_draft(state: AgentState, services: Services):
    """
    根据当前批次中的已选题目写初稿。

    Args:
        state: 选题、创作要求和资料集等工作流数据。改稿时还包含父稿编号和修改意见。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        初稿版本编号及清空的核查结果、审核决定。
    """
    topic = await services.topics.get_topic(state["selected_topic_id"], state["topic_batch"]["id"])
    manuscript = await services.manuscripts.write(state["project_id"], state["brief"], topic, state["source_set_id"])
    return {"draft_version_id": manuscript["id"], "check_result": None, "review_decision": None}


async def revise_draft(state: AgentState, services: Services):
    """
    使用上一版正文和退回意见生成修订稿。

    Args:
        state: 选题、创作要求和资料集等工作流数据。改稿时还包含父稿编号和修改意见。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        新稿编号，同时清空旧核查、批准、渠道成品及发布相关字段。
    """
    decision = state["review_decision"]
    topic = await services.topics.get_topic(state["selected_topic_id"], state["topic_batch"]["id"])
    manuscript = await services.manuscripts.write(
        state["project_id"], state["brief"], topic, state["source_set_id"],
        # 父稿编号用于追踪修改历史，反馈用于告诉模型本次要改什么。
        parent_id=state["draft_version_id"], feedback=decision["feedback"],
    )
    return {
        # 修订稿需要重新核查和批准。旧版成品及发布确认不能直接用于新稿。
        "draft_version_id": manuscript["id"], "check_result": None, "review_decision": None,
        "approved_version_id": None, "xhs_result": None, "wechat_result": None,
        "generation_status": None, "release_id": None, "publish_plan": None,
        "publish_confirmation": None, "publication_ids": {},
    }
