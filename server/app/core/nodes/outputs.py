"""
双渠道制作与重试节点。

小红书和公众号读取同一个 approved_version_id。两个分支汇合后才判断能否进入预览。
局部重试仅返回需要更新的渠道字段，LangGraph 保留其余结果。
"""

from langgraph.types import interrupt

from app.core.errors import require
from app.core.services.container import Services
from app.core.state import AgentState, channel_ready


async def build_xhs(state: AgentState, services: Services):
    """
    把已审稿件制作成小红书图文包。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        xhs_result，包括图片、配套文案、来源版本和失败页等信息。
    """
    # 只有同一已审版本的旧图片可以复用，制作服务会核对来源版本。
    result = await services.xhs.build(
        state["project_id"], state["brief"], state["approved_version_id"], state["check_result"],
        previous=state.get("xhs_result"),
    )
    return {"xhs_result": result}


async def build_wechat(state: AgentState, services: Services):
    """
    把已审稿件排版成公众号文章。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        wechat_result，包括文章文件、摘要、来源版本和制作状态。
    """
    result = await services.wechat.build(
        state["project_id"], state["brief"], state["approved_version_id"], state["check_result"],
    )
    return {"wechat_result": result}


async def collect_outputs(state: AgentState, services: Services):
    """
    汇总两个并行分支的制作结果，检查成品状态和来源版本。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        全部就绪时清空待办，否则附带重试待办。
    """
    xhs_ready = channel_ready(state, "xhs_result")
    wechat_ready = channel_ready(state, "wechat_result")
    # 只有两种渠道都来自当前已审版本，才能进入发布预览。
    if xhs_ready and wechat_ready:
        return {"pending_action": None}
    # 把失败页和两个渠道的就绪情况交给运营查看，重试目标绑定当前已审版本。
    async with services.db.transaction() as conn:
        pending = await services.reviews.create_task(
            state["project_id"], "generation_retry", state["approved_version_id"], ["retry"],
            {"xhs_failed_pages": (state.get("xhs_result") or {}).get("failed_pages", []),
             "xhs_ready": xhs_ready, "wechat_ready": wechat_ready}, conn=conn,
        )
    return {"pending_action": pending}


async def await_retry(state: AgentState, services: Services):
    """
    暂停工作流，等待运营确认重试当前失败项。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        清空当前重试待办，下一步由 repair_outputs 处理失败项。
    """
    pending = state["pending_action"]
    decision = interrupt({"review_task_id": pending["id"], "type": "generation_retry"})
    require(decision.get("review_task_id") == pending["id"], "stale_review_task", "重试待办已变化")
    return {"pending_action": None}


async def repair_outputs(state: AgentState, services: Services):
    """
    重新制作失败、缺失或来源版本不一致的渠道成品。

    Args:
        state: 已审稿件、核查结果和渠道制作进度等工作流数据。
        services: 运行环境提供的业务服务集合。

    Returns:
        需要替换的渠道结果。已通过的渠道保留在原状态中。
    """
    # 已成功的成品保留不动，只补做失败或版本不一致的渠道。
    updates = {}
    for result_key, build in (("xhs_result", build_xhs), ("wechat_result", build_wechat)):
        if not channel_ready(state, result_key):
            updates.update(await build(state, services))
    return updates
