"""
双渠道制作与重试节点。

小红书和公众号读取同一个 approved_version_id。两个分支汇合后才判断能否进入预览。
局部重试仅返回需要更新的渠道字段，LangGraph 保留其余结果。
"""

from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState


async def _brand_id(state: AgentState, services: Services) -> str:
    """
    从项目记录读取品牌归属。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        品牌编号，用于组织成品文件。
    """
    return await services.projects.get_brand_id(state["project_id"])


async def build_xhs(state: AgentState, services: Services):
    """
    把已审稿件制作成小红书图文包。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        xhs_result，包括图片、配套文案、来源版本和失败页等信息。
    """
    result = await services.xhs.build(
        state["project_id"], await _brand_id(state, services), state["brief"], state["approved_version_id"], state["check_result"]
    )
    return {"xhs_result": result}


async def build_wechat(state: AgentState, services: Services):
    """
    把已审稿件排版成公众号文章。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        wechat_result，包括文章文件、摘要、来源版本和制作状态。
    """
    result = await services.wechat.build(
        state["project_id"], await _brand_id(state, services), state["brief"], state["approved_version_id"], state["check_result"]
    )
    return {"wechat_result": result}


async def collect_outputs(state: AgentState, services: Services):
    """
    汇总两个并行分支的制作结果，检查成品状态和来源版本。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        生成状态 generation_status。全部就绪时清空待办，否则附带重试待办。
    """
    xhs = state.get("xhs_result")
    wechat = state.get("wechat_result")
    xhs_ready = bool(xhs and xhs["status"] == "ready" and xhs["source_version_id"] == state["approved_version_id"])
    wechat_ready = bool(wechat and wechat["status"] == "ready" and wechat["source_version_id"] == state["approved_version_id"])
    # 只有两种渠道都来自当前已审版本，才能进入发布预览。
    status = "all_ready" if xhs_ready and wechat_ready else "partial_ready" if xhs_ready or wechat_ready else "none_ready"
    if status == "all_ready":
        return {"generation_status": status, "pending_action": None}
    # 把失败页和两个渠道的就绪情况交给运营查看，重试目标绑定当前已审版本。
    pending = await services.reviews.create_task(
        state["project_id"], "generation_retry", state["approved_version_id"], ["retry"],
        {"xhs_failed_pages": (xhs or {}).get("failed_pages", []), "xhs_ready": xhs_ready, "wechat_ready": wechat_ready},
    )
    return {"generation_status": status, "pending_action": pending}


async def await_retry(state: AgentState, services: Services):
    """
    暂停工作流，等待运营确认重试当前失败项。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        清空当前重试待办，下一步由 repair_outputs 处理失败项。
    """
    decision = interrupt({"review_task_id": state["pending_action"]["id"], "type": "generation_retry", "generation_status": state["generation_status"]})
    require(decision["action"] == "retry" and decision["review_task_id"] == state["pending_action"]["id"], "invalid_retry", "重试决定无效")
    return {"pending_action": None}


async def repair_outputs(state: AgentState, services: Services):
    """
    重新制作失败、缺失或来源版本不一致的渠道成品。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        需要替换的渠道结果。已通过的渠道保留在原状态中。
    """
    updates = {}
    brand_id = await _brand_id(state, services)
    xhs = state.get("xhs_result")
    wechat = state.get("wechat_result")
    if not xhs or xhs["status"] != "ready" or xhs["source_version_id"] != state["approved_version_id"]:
        # 已成功的成品保留不动，只补做失败或版本不一致的渠道。
        # 只有同一已审版本的旧图片可以复用，避免新稿混入旧版卡片。
        previous = xhs if xhs and xhs.get("source_version_id") == state["approved_version_id"] else None
        updates["xhs_result"] = await services.xhs.build(
            state["project_id"], brand_id, state["brief"], state["approved_version_id"], state["check_result"], previous=previous
        )
    if not wechat or wechat["status"] != "ready" or wechat["source_version_id"] != state["approved_version_id"]:
        updates["wechat_result"] = await services.wechat.build(
            state["project_id"], brand_id, state["brief"], state["approved_version_id"], state["check_result"]
        )
    return updates
