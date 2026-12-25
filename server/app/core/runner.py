from typing import Any

from langgraph.types import Command

from app.core.errors import DomainError
from app.core.state import initial_state


class WorkflowRunner:
    def __init__(self, graph, db) -> None:
        """执行“__init__”这一步业务逻辑。"""
        self.graph = graph
        self.db = db

    @staticmethod
    def config(thread_id: str) -> dict[str, Any]:
        """为工作流设置唯一线程编号和运行上限。"""
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": 60}

    async def start(self, project_id: str, thread_id: str, brief: dict[str, Any]):
        """从头启动工作流，或接着已有保存进度继续。"""
        config = self.config(thread_id)
        current = await self.graph.aget_state(config)
        try:
            # 使用同一个 thread_id 才能找到之前保存的工作流进度，避免重复从头生成。
            if current.values:
                if not current.next:
                    return current.values
                return await self.graph.ainvoke(None, config=config)
            return await self.graph.ainvoke(initial_state(project_id, brief), config=config)
        except Exception as exc:
            await self._failed(project_id, str(exc))
            raise

    async def resume(self, project_id: str, thread_id: str, decision: dict[str, Any]):
        """把人工决定交还给暂停中的工作流。"""
        config = self.config(thread_id)
        current = await self.graph.aget_state(config)
        if not current.values:
            raise DomainError("checkpoint_not_found", "工作流检查点不存在，无法恢复")
        pending = current.values.get("pending_action")
        try:
            # 只有当前暂停的待办和收到的决定对得上，才把决定交回工作流。
            if any(task.interrupts for task in current.tasks):
                if not pending or pending.get("id") != decision["review_task_id"]:
                    return current.values
                return await self.graph.ainvoke(Command(resume=decision), config=config)
            if current.next:
                return await self.graph.ainvoke(None, config=config)
            return current.values
        except Exception as exc:
            await self._failed(project_id, str(exc))
            raise

    async def _failed(self, project_id: str, error: str) -> None:
        """把工作流异常写入项目和运行记录。"""
        await self.db.execute("UPDATE projects SET status = 'failed', current_stage = 'workflow_failed', updated_at = now() WHERE id = %s", (project_id,))
        await self.db.execute("UPDATE workflow_runs SET status = 'failed', last_error = %s, updated_at = now() WHERE project_id = %s", (error, project_id))

    async def restart_preview(self, project_id: str, thread_id: str, release_id: str):
        """保留已完成成品，重新进行发布预览。"""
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
            "publication_ids": {},
        }
        try:
            return await self.graph.ainvoke(state, config=config)
        except Exception as exc:
            await self._failed(project_id, str(exc))
            raise
"""启动或恢复 LangGraph 工作流，并更新运行状态。"""

