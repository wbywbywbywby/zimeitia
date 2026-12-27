"""
工作流启动与恢复模块。

图负责决定下一步，执行器负责找到该线程上一次保存的位置。
后台任务通过 start()、resume() 或 restart_preview() 进入工作流。
"""

from typing import Any

from langgraph.types import Command

from app.core.errors import DomainError
from app.core.state import initial_state


class WorkflowRunner:
    def __init__(self, graph, db) -> None:
        """
        保存编译后的工作流和失败记录所需的数据库对象。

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
        current = await self.graph.aget_state(config)
        try:
            # 使用同一个 thread_id 才能找到之前保存的工作流进度，避免重复从头生成。
            if current.values:
                if not current.next:
                    return current.values
                return await self.graph.ainvoke(None, config=config)
            return await self.graph.ainvoke(state or initial_state(project_id, brief), config=config)
        except Exception as exc:
            await self._failed(project_id, str(exc))
            raise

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
        current = await self.graph.aget_state(config)
        if not current.values:
            raise DomainError("checkpoint_not_found", "工作流检查点不存在，无法恢复")
        pending = current.values.get("pending_action")
        try:
            # 只有当前暂停的待办和收到的决定对得上，才把决定交回工作流。
            # 只有仍处于人工中断时，才需要用 Command(resume=...) 提交决定。
            if any(task.interrupts for task in current.tasks):
                if not pending or pending.get("id") != decision["review_task_id"]:
                    return current.values
                return await self.graph.ainvoke(Command(resume=decision), config=config)
            # 决定已消费但后续节点故障时，从检查点继续执行。重复提交旧决定会干扰新待办。
            if current.next:
                return await self.graph.ainvoke(None, config=config)
            return current.values
        except Exception as exc:
            await self._failed(project_id, str(exc))
            raise

    async def _failed(self, project_id: str, error: str) -> None:
        """
        把失败状态写入项目和工作流运行记录，供进度查询使用。

        Args:
            project_id: 本次创作任务的编号。
            error: 本次执行的错误说明。
        """
        await self.db.execute("UPDATE projects SET status = 'failed', current_stage = 'workflow_failed', updated_at = now() WHERE id = %s", (project_id,))
        await self.db.execute("UPDATE workflow_runs SET status = 'failed', last_error = %s, updated_at = now() WHERE project_id = %s", (error, project_id))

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
        current = await self.graph.aget_state(config)
        if not current.values:
            raise DomainError("checkpoint_not_found", "工作流检查点不存在，无法重新预览")
        if current.values.get("generation_status") != "all_ready":
            raise DomainError("outputs_not_ready", "成品未全部就绪，不能重新预览")
        # 复用已完成的创作内容，只清空旧发布决定并重新走预览步骤。
        state = {
            **current.values,
            "release_id": release_id,
            "pending_action": None,
            "publish_plan": {"status": "reopen_preview"},
            "publish_confirmation": None,
        }
        try:
            return await self.graph.ainvoke(state, config=config)
        except Exception as exc:
            await self._failed(project_id, str(exc))
            raise
