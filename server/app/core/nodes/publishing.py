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
    require(state["generation_status"] == "all_ready", "outputs_not_ready", "成品未全部就绪")
    release, pending = await services.publishing.prepare_release(
        state["project_id"], state["approved_version_id"], state["xhs_result"], state["wechat_result"]
    )
    return {"release_id": release["id"], "pending_action": pending}


async def review_release(state: AgentState, services: Services):
    """
    暂停等待运营选择手动导出或确认自动发布。

    Args:
        state: 当前已审版本、两渠道成品和发布计划等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        发布计划和确认记录的编号。手动方式的确认记录为空。
    """
    # 预览待办已由 prepare_preview 创建，运营确认后才生成发布计划。
    decision = interrupt({"review_task_id": state["pending_action"]["id"], "type": "release_preview", "release_id": state["release_id"]})
    require(decision.get("release_id") == state["release_id"] and decision["action"] in {"manual", "auto"}, "stale_release", "发布决定不属于当前成品组合")
    plan, confirmation = await services.publishing.create_plan(state["project_id"], state["release_id"], decision)
    return {
        "publish_plan": {"id": plan["id"]},
        "publish_confirmation": {"id": confirmation["id"]} if confirmation else None,
        "pending_action": None,
    }


async def register_publications(state: AgentState, services: Services):
    """
    按已确认的计划登记各渠道发布记录。

    Args:
        state: 当前已审版本、两渠道成品和发布计划等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        登记结果由发布记录接口查询，工作流状态无需更新。
    """
    await services.publishing.register(
        state["project_id"], state["release_id"], state["publish_plan"], state.get("publish_confirmation")
    )
    return {}
