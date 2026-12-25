from functools import wraps

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.core.nodes import evidence, outputs, publishing, review, topics, writing
from app.core.services.container import Services
from app.core.state import AgentState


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


def build_graph(services: Services, checkpointer: BaseCheckpointSaver):
    """创建并连接整个内容生产工作流。"""
    builder = StateGraph(AgentState)
    for name, function in NODE_FUNCTIONS.items():
        @wraps(function)
        async def staged(state, _function=function, _name=name):
            # 每到一个步骤就记下进度，页面才能显示任务现在走到哪了。
            """执行一个工作流步骤并记录当前进度。"""
            if _name not in {"choose_topic", "review_draft", "await_retry", "review_release"}:
                await services.projects.mark_stage(state["project_id"], _name)
            return await _function(state, services)
        builder.add_node(name, staged)
    builder.add_conditional_edges(
        START,
        lambda state: "prepare_preview" if (state.get("publish_plan") or {}).get("status") == "reopen_preview" else "propose_topics",
        {"prepare_preview": "prepare_preview", "propose_topics": "propose_topics"},
    )
    builder.add_edge("propose_topics", "choose_topic")
    builder.add_conditional_edges("choose_topic", lambda state: "regenerate" if not state.get("selected_topic_id") else "selected", {"regenerate": "propose_topics", "selected": "prepare_sources"})
    builder.add_edge("prepare_sources", "write_draft")
    builder.add_edge("write_draft", "verify_draft")
    builder.add_edge("verify_draft", "review_draft")
    builder.add_conditional_edges("review_draft", lambda state: state["review_decision"]["action"], {"supplement": "update_sources", "revise": "revise_draft", "approve": "approve_version"})
    builder.add_edge("update_sources", "verify_draft")
    builder.add_edge("revise_draft", "verify_draft")
    builder.add_edge("approve_version", "build_xhs")
    builder.add_edge("approve_version", "build_wechat")
    # 两个渠道的成品可以同时制作，之后汇总结果再决定下一步。
    builder.add_edge(["build_xhs", "build_wechat"], "collect_outputs")
    builder.add_conditional_edges("collect_outputs", lambda state: state["generation_status"], {"all_ready": "prepare_preview", "partial_ready": "await_retry", "none_ready": "await_retry"})
    builder.add_edge("await_retry", "repair_outputs")
    builder.add_edge("repair_outputs", "collect_outputs")
    builder.add_edge("prepare_preview", "review_release")
    builder.add_edge("review_release", "register_publications")
    builder.add_edge("register_publications", END)
    return builder.compile(checkpointer=checkpointer)
"""把选题、写作、核查和发布节点连成一条可暂停的工作流。"""

