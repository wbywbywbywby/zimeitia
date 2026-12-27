"""
AgentState 工作流状态定义。

每次创作拥有独立的 thread_id。图在节点之间传递项目要求、版本编号和步骤结果。
完整稿件、凭据和数据库连接由各自的服务管理。
"""

from typing import Any, Literal, TypedDict


class AgentState(TypedDict, total=False):
    """所有工作流节点共用的 15 个字段，像一张在步骤之间传递的工作表。"""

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
    # 并行分支分别更新自己的结果，汇总节点根据两份成品决定下一步。
    xhs_result: dict[str, Any] | None
    wechat_result: dict[str, Any] | None
    # 预览组合、发布计划和确认记录。
    release_id: str | None
    publish_plan: dict[str, Any] | None
    publish_confirmation: dict[str, Any] | None


def initial_state(project_id: str, brief: dict[str, Any]) -> AgentState:
    """
    创建新任务的初始状态。

    Args:
        project_id: 本次创作任务的编号。
        brief: 创作要求，包含物种、受众、写作要求等信息。

    Returns:
        只写入项目编号和创作要求，其余字段由对应节点产生。
    """
    return AgentState(project_id=project_id, brief=brief)


def channel_ready(state: AgentState, result_key: Literal["xhs_result", "wechat_result"]) -> bool:
    result = state.get(result_key)
    return bool(result and result["status"] == "ready" and result["source_version_id"] == state["approved_version_id"])
