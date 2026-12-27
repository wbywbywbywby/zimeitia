"""
发布预览、确认与登记节点。

图在发布记录登记后结束。手动导出和链接回填由接口处理，
自动发布的执行和回执跟踪由发布服务负责。
"""

from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def prepare_preview(state: AgentState, services: Services):
    """
    检查两个渠道均已就绪，建立成品组合并创建预览待办。

    Args:
        state: 当前已审版本、两渠道成品和发布计划等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        成品组合编号 release_id 和待办 pending_action。
    """
    xhs, wechat = state.get("xhs_result"), state.get("wechat_result")
    require(xhs is not None and wechat is not None, "outputs_not_ready", "成品未全部就绪")
    release, pending = await services.publishing.prepare_release(
        state["project_id"], state["approved_version_id"], xhs, wechat
    )
    return {"release_id": release["id"], "pending_action": pending}


async def review_release(state: AgentState, services: Services):
    """
    等待运营确认，在同一事务中保存计划并登记各渠道发布记录。

    Args:
        state: 当前已审版本、两渠道成品和发布计划等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        发布计划和确认记录的编号。手动方式的确认记录为空。
    """
    # 回退到导出阶段或恢复旧检查点时，直接使用已确认的计划。
    if not state.get("pending_action"):
        await services.publishing.register(
            state["project_id"], state["release_id"], state["publish_plan"], state.get("publish_confirmation"),
            state=state,
        )
        return {}

    # 预览待办已由 prepare_preview 创建，运营确认后才生成发布计划。
    decision = interrupt({"review_task_id": state["pending_action"]["id"], "type": "release_preview", "release_id": state["release_id"]})
    require(decision.get("review_task_id") == state["pending_action"]["id"], "stale_review_task", "发布待办已变化")
    return await services.publishing.confirm_and_register(state, decision)
