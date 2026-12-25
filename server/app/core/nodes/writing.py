from app.core.services.container import Services
from app.core.state import AgentState


async def write_draft(state: AgentState, services: Services):
    """围绕已选选题生成第一版稿件。"""
    topic = await services.topics.get_topic(state["selected_topic_id"], state["topic_batch"]["id"])
    manuscript = await services.manuscripts.write(state["project_id"], state["brief"], topic, state["source_set_id"])
    return {"draft_version_id": manuscript["id"], "check_result": None, "review_decision": None}


async def revise_draft(state: AgentState, services: Services):
    """根据审核意见生成一个新的稿件版本。"""
    decision = state["review_decision"]
    topic = await services.topics.get_topic(state["selected_topic_id"], state["topic_batch"]["id"])
    manuscript = await services.manuscripts.write(
        state["project_id"], state["brief"], topic, state["source_set_id"],
        parent_id=state["draft_version_id"], feedback=decision["feedback"],
    )
    return {
        "draft_version_id": manuscript["id"], "check_result": None, "review_decision": None,
        "approved_version_id": None, "xhs_result": None, "wechat_result": None,
        "generation_status": None, "release_id": None, "publish_plan": None,
        "publish_confirmation": None, "publication_ids": {},
    }

"""工作流节点：根据选题生成稿件草稿。"""

