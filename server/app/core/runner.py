"""
工作流启动与恢复模块。

图负责决定下一步，执行器负责找到该线程上一次保存的位置。
后台任务通过 start()、resume() 或 restart_preview() 进入工作流。
"""

import logging
from typing import Any

from langgraph.types import Command, StateSnapshot
from psycopg import OperationalError

from app.core.errors import DomainError
from app.core.graph import NODE_FUNCTIONS
from app.core.state import initial_state
from app.core.usage import stream_preview


class WorkflowRunner:
    def __init__(self, graph, db) -> None:
        """
        保存编译后的工作流和更新文字预览所需的数据库对象。

        Args:
            graph: 已编译并绑定检查点的 LangGraph 工作流。
            db: 业务数据库访问对象。
        """
        self.graph = graph
        self.db = db

    @staticmethod
    def config(thread_id: str) -> dict[str, Any]:
        """
        构造 LangGraph 的线程配置。

        Args:
            thread_id: 工作流线程编号，用于读取原来的检查点。

        Returns:
            包含 thread_id 和 60 步递归上限的配置字典。
        """
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": 60}

    async def get_state(self, config) -> StateSnapshot:
        """暂停时，待办和阶段内的最新结果还在子图的检查点中。"""
        current = await self.graph.aget_state(config, subgraphs=True)
        for task in current.tasks:
            if task.interrupts and task.state is not None:
                return task.state
        return current

    async def _continue(self, project_id, config, current):
        if current.next:
            return await self._invoke(project_id, config, None)

        # 旧版单图的待执行节点在新主图里没有同名入口。只在首次恢复时转入对应子图。
        saved = await self.graph.checkpointer.aget_tuple(config)
        channels = saved.checkpoint["channel_values"]
        nodes = [name for name in NODE_FUNCTIONS if f"branch:to:{name}" in channels]
        if "branch:to:register_publications" in channels:
            nodes = ["review_release"]
        join = "join:build_xhs+build_wechat:collect_outputs"
        if join in channels:
            nodes = ["collect_outputs"]
        if not nodes:
            return current.values
        # 并行执行中断时，已完成分支的输出可能还在检查点的待合并写入里。
        state = current.values.copy()
        if len(nodes) == 2:
            for _, key, value in saved.pending_writes:
                if key == join:
                    nodes.remove(value)
                elif key in ("xhs_result", "wechat_result"):
                    state[key] = value
        config["configurable"]["legacy_nodes"] = nodes or ["collect_outputs"]
        return await self._invoke(project_id, config, state)

    async def start(self, project_id: str, thread_id: str, brief: dict[str, Any], state=None):
        """
        启动新项目，或继续已有线程的未完成步骤。

        Args:
            project_id: 本次创作任务的编号。
            thread_id: 工作流线程编号，用于读取原来的检查点。
            brief: 创作要求，包含物种、受众、写作要求等信息。
            state: 回滚后恢复的阶段状态。

        Returns:
            执行到下一个人工暂停点或结束时的工作流状态。
        """
        config = self.config(thread_id)
        current = await self.get_state(config)
        # 使用同一个 thread_id 才能找到之前保存的工作流进度，避免重复从头生成。
        if not current.values:
            return await self._invoke(project_id, config, state or initial_state(project_id, brief))
        if any(task.interrupts for task in current.tasks) or (not current.next and current.values.get("pending_action")):
            return current.values
        return await self._continue(project_id, config, current)

    async def resume(self, project_id: str, thread_id: str, decision: dict[str, Any]):
        """
        恢复人工暂停点，或在决定已消费后继续未完成的步骤。

        如果当前暂停的是另一条待办，旧决定会被忽略。没有检查点时抛出业务错误。

        Args:
            project_id: 本次创作任务的编号。
            thread_id: 工作流线程编号，用于读取原来的检查点。
            decision: 人工决定，包含待办编号、操作类型及业务参数。

        Returns:
            本次执行后的状态，或当前无需继续执行的状态。
        """
        config = self.config(thread_id)
        current = await self.get_state(config)
        if not current.values:
            raise DomainError("checkpoint_not_found", "工作流检查点不存在，无法恢复")
        # 决定可能在中断点写入检查点前就已被接受，也可能已消费但后续节点故障。
        if any(task.interrupts for task in current.tasks):
            state = current.values
        else:
            state = await self._continue(project_id, config, current)
            if not state.get("__interrupt__"):
                return state

        # 重试时只向同一条待办提交决定，避免旧决定干扰新待办。
        pending = state.get("pending_action")
        if pending and pending["id"] == decision.get("review_task_id"):
            return await self._invoke(project_id, config, Command(resume=decision))
        return state

    async def _invoke(self, project_id: str, config: dict[str, Any], state):
        async def preview(text: str) -> None:
            try:
                await self.db.execute(
                    "UPDATE workflow_runs SET stream_text = %s WHERE project_id = %s", (text, project_id)
                )
            except OperationalError:
                logging.warning("项目 %s 暂时无法更新文字预览", project_id)

        context = stream_preview.set(preview)
        try:
            result = await self.graph.ainvoke(state, config=config)
            if result.get("__interrupt__"):
                return {**(await self.get_state(config)).values, "__interrupt__": result["__interrupt__"]}
            return result
        finally:
            stream_preview.reset(context)

    async def restart_preview(self, project_id: str, thread_id: str, release_id: str):
        """
        保留已经通过审核的两份成品，重新进入发布预览。

        Args:
            project_id: 本次创作任务的编号。
            thread_id: 工作流线程编号，用于读取原来的检查点。
            release_id: 预览中两份渠道成品的组合编号。

        Returns:
            新预览待办生成后的工作流状态。
        """
        config = self.config(thread_id)
        current = await self.get_state(config)
        if not current.values:
            raise DomainError("checkpoint_not_found", "工作流检查点不存在，无法重新预览")
        plan = current.values.get("publish_plan") or {}
        if plan.get("status") == "reopen_preview" and current.values.get("release_id") == release_id:
            if any(task.interrupts for task in current.tasks) or not current.next:
                return current.values
            return await self._invoke(project_id, config, None)
        # 复用已完成的创作内容，只清空旧发布决定并重新走预览步骤。
        state = {
            **current.values,
            "release_id": release_id,
            "pending_action": None,
            "publish_plan": {"status": "reopen_preview"},
            "publish_confirmation": None,
        }
        return await self._invoke(project_id, config, state)
