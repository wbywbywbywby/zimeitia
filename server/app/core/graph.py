"""
LangGraph 工作流定义模块。

这里集中注册 17 个节点，定义节点之间的顺序、条件分支和并行汇合。
节点实现位于 nodes/，业务读写由 services/ 和 channels/ 处理。
启动时注入 PostgreSQL 检查点。
"""

from functools import wraps
from time import perf_counter

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb

from app.core.nodes import evidence, outputs, publishing, review, topics, writing
from app.core.rollback import save_stage
from app.core.services.container import Services
from app.core.state import AgentState
from app.core.usage import stream_preview, token_counts


# 节点名称供边和检查点引用。右侧是 nodes/ 中的实际处理函数。
NODE_FUNCTIONS = {
    "propose_topics": topics.propose_topics,
    "choose_topic": topics.choose_topic,
    "prepare_sources": evidence.prepare_sources,
    "write_draft": writing.write_draft,
    "verify_draft": evidence.verify_draft,
    "review_draft": review.review_draft,
    "update_sources": evidence.update_sources,
    "revise_draft": writing.revise_draft,
    "approve_version": review.approve_version,
    "build_xhs": outputs.build_xhs,
    "build_wechat": outputs.build_wechat,
    "collect_outputs": outputs.collect_outputs,
    "await_retry": outputs.await_retry,
    "repair_outputs": outputs.repair_outputs,
    "prepare_preview": publishing.prepare_preview,
    "review_release": publishing.review_release,
    "register_publications": publishing.register_publications,
}


WAITING_NODES = {
    "topic_selection": "choose_topic",
    "draft_review": "review_draft",
    "generation_retry": "await_retry",
    "release_preview": "review_release",
}
STAGE_ENTRIES = {
    "choose_topic": "topics",
    "review_draft": "draft",
    "await_retry": "preview",
    "review_release": "preview",
    "register_publications": "publications",
}


def start_node(state):
    pending = state.get("pending_action")
    if pending:
        return WAITING_NODES[pending["type"]]
    plan = state.get("publish_plan") or {}
    if plan.get("status") == "reopen_preview":
        return "prepare_preview"
    return "register_publications" if plan.get("id") else "propose_topics"


def build_graph(services: Services, checkpointer: BaseCheckpointSaver):
    """
    构建并编译内容运营工作流。

    工作流逻辑：
        1. 新任务生成候选题，运营选定后整理资料并写初稿。
        2. 核查后暂停审稿。补证或退稿都要重新核查，批准后锁定稿件版本。
        3. 小红书和公众号同时制作。任一渠道失败时，等待运营确认局部重试。
        4. 两份成品都合格后进入预览，确认发布方式并登记各渠道记录。
        5. 重新预览的任务从入口直接跳到 prepare_preview，复用已完成的成品。

    Args:
        services: 运行环境提供的业务服务集合。
        checkpointer: 按线程保存状态和执行位置的检查点实现。

    Returns:
        已编译的工作流图。调用方可用同一 thread_id 启动或恢复任务。
    """
    # 使用 AgentState 定义节点之间共享的状态字段。
    builder = StateGraph(AgentState)
    # 将服务集合注入节点。用默认参数固定本轮的函数和名称，避免闭包引用循环的最后一项。
    for name, function in NODE_FUNCTIONS.items():
        @wraps(function)
        async def staged(state, _function=function, _name=name):
            """执行一个工作流步骤并记录当前进度。"""
            if _name in STAGE_ENTRIES:
                await save_stage(services.db, STAGE_ENTRIES[_name], state)
            # 等待节点的上游已将项目标记为等待人工决定。此时写入 running 会覆盖待办状态。
            if _name not in WAITING_NODES.values():
                await services.projects.mark_stage(state["project_id"], _name)
            async def preview(text: str) -> None:
                await services.db.execute(
                    "UPDATE workflow_runs SET stream_text = %s WHERE project_id = %s",
                    (text, state["project_id"]),
                )

            preview_context = stream_preview.set(preview)
            counts = []
            context = token_counts.set(counts)
            started = perf_counter()
            paused = False
            try:
                return await _function(state, services)
            except GraphInterrupt:
                # 人工确认后会重新执行该节点，只记录恢复后的执行。
                paused = True
                raise
            finally:
                stream_preview.reset(preview_context)
                token_counts.reset(context)
                if not paused:
                    stats = {
                        "node": _name,
                        "duration_ms": round((perf_counter() - started) * 1000, 2),
                        "tokens": sum(count for count in counts if count is not None),
                        "incomplete": None in counts,
                    }
                    await services.db.execute(
                        "UPDATE workflow_runs SET node_stats = node_stats || %s WHERE project_id = %s",
                        (Jsonb([stats]), state["project_id"]),
                    )
        builder.add_node(name, staged)
    builder.add_conditional_edges(
        # 新任务从选题开始。重新预览时复用已完成的稿件和成品。
        START,
        start_node,
        {name: name for name in ("propose_topics", "prepare_preview", *STAGE_ENTRIES)},
    )
    # 1. 选题。换一批时 selected_topic_id 为空，沿条件边回到 propose_topics。
    builder.add_edge("propose_topics", "choose_topic")
    builder.add_conditional_edges("choose_topic", lambda state: "regenerate" if not state.get("selected_topic_id") else "selected", {"regenerate": "propose_topics", "selected": "prepare_sources"})
    # 2. 写稿与审核。稿件和资料均按版本编号读取，核查结果随待办交给运营。
    builder.add_edge("prepare_sources", "write_draft")
    builder.add_edge("write_draft", "verify_draft")
    builder.add_edge("verify_draft", "review_draft")
    # 审核节点只写入决定。由这里根据 action 选择补证、改稿或批准。
    builder.add_conditional_edges("review_draft", lambda state: state["review_decision"]["action"], {"supplement": "update_sources", "revise": "revise_draft", "approve": "approve_version"})
    builder.add_edge("update_sources", "verify_draft")
    builder.add_edge("revise_draft", "verify_draft")
    # 3. 一次批准启动两个分支。每个分支只写自己的结果字段。
    builder.add_edge("approve_version", "build_xhs")
    builder.add_edge("approve_version", "build_wechat")
    # 汇合边等待两个分支都返回，避免只拿到一份成品就开始预览。
    builder.add_edge(["build_xhs", "build_wechat"], "collect_outputs")
    # 部分成功和全部失败都等待人工确认。修复完成后再次核对两个渠道。
    builder.add_conditional_edges("collect_outputs", lambda state: state["generation_status"], {"all_ready": "prepare_preview", "partial_ready": "await_retry", "none_ready": "await_retry"})
    builder.add_edge("await_retry", "repair_outputs")
    builder.add_edge("repair_outputs", "collect_outputs")
    # 4. 预览后登记发布记录。手动模式等待导出，自动模式另建发布任务。
    builder.add_edge("prepare_preview", "review_release")
    # 发布确认与登记分开，便于在登记时再次核对计划。
    builder.add_edge("review_release", "register_publications")
    builder.add_edge("register_publications", END)
    # 编译时绑定检查点。人工暂停由节点里的 interrupt() 触发。
    return builder.compile(checkpointer=checkpointer)
