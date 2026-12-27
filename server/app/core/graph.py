"""主图串联选题、写稿、双渠道制作和发布四个阶段。"""

from functools import partial

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.core.nodes import evidence, outputs, publishing, review, topics, writing
from app.core.nodes.execution import run_node
from app.core.services.container import Services
from app.core.state import AgentState


# 节点名同时用于图中的边和旧版检查点。
STAGE_NODES = {
    "topic_graph": {
        "propose_topics": topics.propose_topics,
        "choose_topic": topics.choose_topic,
    },
    "writing_graph": {
        "prepare_sources": evidence.prepare_sources,
        "write_draft": writing.write_draft,
        "verify_draft": evidence.verify_draft,
        "review_draft": review.review_draft,
        "update_sources": evidence.update_sources,
        "revise_draft": writing.revise_draft,
        "approve_version": review.approve_version,
    },
    "outputs_graph": {
        "build_xhs": outputs.build_xhs,
        "build_wechat": outputs.build_wechat,
        "collect_outputs": outputs.collect_outputs,
        "await_retry": outputs.await_retry,
        "repair_outputs": outputs.repair_outputs,
    },
    "release_graph": {
        "prepare_preview": publishing.prepare_preview,
        "review_release": publishing.review_release,
    },
}
NODE_FUNCTIONS = {name: fn for nodes in STAGE_NODES.values() for name, fn in nodes.items()}

PENDING_STAGES = {
    "topic_selection": "topic_graph",
    "draft_review": "writing_graph",
    "generation_retry": "outputs_graph",
    "release_preview": "release_graph",
}


def stage_graph(services: Services, stage: str, entry: str | list[str], waiting: str, snapshot: str) -> StateGraph:
    nodes = STAGE_NODES[stage]
    graph = StateGraph(AgentState)
    for name, function in nodes.items():
        graph.add_node(name, partial(
            run_node, name=name, function=function, services=services,
            snapshot=snapshot if name == waiting else None,
        ))

    def start(state: AgentState, config: RunnableConfig):
        # 旧版单图的检查点记录的是具体节点，升级后从该节点继续。
        legacy = config["configurable"].get("legacy_nodes")
        if legacy and legacy[0] in nodes:
            return legacy
        if state.get("pending_action") or (stage == "release_graph" and (state.get("publish_plan") or {}).get("id")):
            return waiting
        return entry

    graph.add_conditional_edges(START, start, list(nodes))
    return graph


def topic_graph(services: Services):
    graph = stage_graph(services, "topic_graph", "propose_topics", "choose_topic", "topics")
    graph.add_edge("propose_topics", "choose_topic")
    graph.add_conditional_edges(
        "choose_topic", lambda state: END if state.get("selected_topic_id") else "propose_topics",
        [END, "propose_topics"],
    )
    return graph.compile()


def writing_graph(services: Services):
    graph = stage_graph(services, "writing_graph", "prepare_sources", "review_draft", "draft")
    graph.add_edge("prepare_sources", "write_draft")
    graph.add_edge("write_draft", "verify_draft")
    graph.add_edge("verify_draft", "review_draft")
    graph.add_conditional_edges(
        "review_draft", lambda state: state["review_decision"]["action"],
        {"supplement": "update_sources", "revise": "revise_draft", "approve": "approve_version"},
    )
    graph.add_edge("update_sources", "verify_draft")
    graph.add_edge("revise_draft", "verify_draft")
    graph.add_edge("approve_version", END)
    return graph.compile()


def outputs_graph(services: Services):
    channels = ["build_xhs", "build_wechat"]
    graph = stage_graph(services, "outputs_graph", channels, "await_retry", "preview")
    # 两个分支在同一步并行执行，下一步只调度一次汇总。旧任务也可以只恢复未完成的分支。
    for channel in channels:
        graph.add_edge(channel, "collect_outputs")
    graph.add_conditional_edges(
        "collect_outputs", lambda state: "await_retry" if state.get("pending_action") else END,
        ["await_retry", END],
    )
    graph.add_edge("await_retry", "repair_outputs")
    graph.add_edge("repair_outputs", "collect_outputs")
    return graph.compile()


def release_graph(services: Services):
    graph = stage_graph(services, "release_graph", "prepare_preview", "review_release", "preview")
    graph.add_edge("prepare_preview", "review_release")
    graph.add_edge("review_release", END)
    return graph.compile()


def start_stage(state: AgentState, config: RunnableConfig) -> str:
    legacy = config["configurable"].get("legacy_nodes")
    if legacy:
        return next(stage for stage, nodes in STAGE_NODES.items() if legacy[0] in nodes)
    # 回滚使用新线程，按快照中的待办直接进入对应阶段。
    pending = state.get("pending_action")
    if pending:
        return PENDING_STAGES[pending["type"]]
    return "release_graph" if state.get("publish_plan") else "topic_graph"


def build_graph(services: Services, checkpointer: BaseCheckpointSaver):
    graph = StateGraph(AgentState)
    graph.add_node("topic_graph", topic_graph(services))
    graph.add_node("writing_graph", writing_graph(services))
    graph.add_node("outputs_graph", outputs_graph(services))
    graph.add_node("release_graph", release_graph(services))
    graph.add_conditional_edges(START, start_stage, list(STAGE_NODES))
    graph.add_edge("topic_graph", "writing_graph")
    graph.add_edge("writing_graph", "outputs_graph")
    graph.add_edge("outputs_graph", "release_graph")
    graph.add_edge("release_graph", END)
    return graph.compile(checkpointer=checkpointer)
