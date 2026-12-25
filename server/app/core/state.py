from typing import Any, Literal, TypedDict


GenerationStatus = Literal["all_ready", "partial_ready", "none_ready"]


class AgentState(TypedDict, total=False):
    """所有工作流节点共用的 17 个字段，像一张在步骤之间传递的工作表。"""

    project_id: str
    brief: dict[str, Any]
    topic_batch: dict[str, Any] | None
    selected_topic_id: str | None
    source_set_id: str | None
    draft_version_id: str | None
    check_result: dict[str, Any] | None
    pending_action: dict[str, Any] | None
    review_decision: dict[str, Any] | None
    approved_version_id: str | None
    xhs_result: dict[str, Any] | None
    wechat_result: dict[str, Any] | None
    generation_status: GenerationStatus | None
    release_id: str | None
    publish_plan: dict[str, Any] | None
    publish_confirmation: dict[str, Any] | None
    publication_ids: dict[str, str]


def initial_state(project_id: str, brief: dict[str, Any]) -> AgentState:
    """创建工作流开始时的空白状态。"""
    return AgentState(
        project_id=project_id,
        brief=brief,
        topic_batch=None,
        selected_topic_id=None,
        source_set_id=None,
        draft_version_id=None,
        check_result=None,
        pending_action=None,
        review_decision=None,
        approved_version_id=None,
        xhs_result=None,
        wechat_result=None,
        generation_status=None,
        release_id=None,
        publish_plan=None,
        publish_confirmation=None,
        publication_ids={},
    )

"""定义工作流各步骤之间传递的共享数据。"""


