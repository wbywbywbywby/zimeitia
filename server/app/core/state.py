"""
AgentState 工作流状态定义。

每次创作拥有独立的 thread_id。图在节点之间传递项目要求、版本编号和步骤结果。
完整稿件、凭据和数据库连接由各自的服务管理。
"""

from typing import Any, Literal, TypedDict


GenerationStatus = Literal["all_ready", "partial_ready", "none_ready"]


class AgentState(TypedDict, total=False):
    """所有工作流节点共用的 17 个字段，像一张在步骤之间传递的工作表。"""

    # 创作要求和选题。换一批时清空已选题目，等待新批次。
    project_id: str
    brief: dict[str, Any]
    topic_batch: dict[str, Any] | None
    selected_topic_id: str | None
    # 稿件及核查版本。补证会变更资料集，退回改稿会变更稿件版本。
    source_set_id: str | None
    draft_version_id: str | None
    check_result: dict[str, Any] | None
    # 未处理的待办与已收到的决定。处理完毕后由相关节点清空。
    pending_action: dict[str, Any] | None
    review_decision: dict[str, Any] | None
    # 只有批准节点可以设置已审稿件版本，两个渠道都从这个版本读取正文。
    approved_version_id: str | None
    # 并行分支分别更新自己的结果，汇总节点统一计算生成状态。
    xhs_result: dict[str, Any] | None
    wechat_result: dict[str, Any] | None
    generation_status: GenerationStatus | None
    # 预览组合、发布计划和确认记录。publication_ids 按渠道保存发布编号。
    release_id: str | None
    publish_plan: dict[str, Any] | None
    publish_confirmation: dict[str, Any] | None
    publication_ids: dict[str, str]


def initial_state(project_id: str, brief: dict[str, Any]) -> AgentState:
    """
    创建新任务的初始状态。

    Args:
        project_id: 本次创作任务的编号。
        brief: 创作要求，包含栏目、物种、受众、写作要求等信息。

    Returns:
        包含 17 个字段的状态字典，尚未生成的内容为空。
    """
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
