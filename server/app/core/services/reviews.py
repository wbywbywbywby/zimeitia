"""
人工待办和决定服务。

工作流节点创建待办，HTTP 接口提交决定，后台任务把决定带回原线程。
同一条待办的有效决定只保存一次。
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app.core.errors import DomainError, require
from app.core.ids import new_id
from app.infrastructure.database import Database


Validator = Callable[[AsyncConnection[Any], dict[str, Any]], Awaitable[dict[str, Any]]]


class ReviewService:
    def __init__(self, db: Database) -> None:
        """
        保存业务数据库访问对象。

        Args:
            db: 业务数据库访问对象。
        """
        self.db = db

    @asynccontextmanager
    async def transaction(self, conn: AsyncConnection[Any] | None = None) -> AsyncIterator[AsyncConnection[Any]]:
        """
        获取当前操作使用的事务连接。

        Args:
            conn: 已有事务连接，省略时由本方法开启新的事务。

        Returns:
            在异步上下文内提供可执行 SQL 的连接。
        """
        if conn is not None:
            yield conn
        else:
            async with self.db.transaction() as new_conn:
                yield new_conn

    async def create_task(
        self,
        project_id: str,
        task_type: str,
        target_id: str,
        allowed_actions: list[str],
        payload: dict[str, Any] | None = None,
        *,
        conn: AsyncConnection[Any] | None = None,
    ) -> dict[str, Any]:
        """
        创建待办并更新项目等待状态。已有同一目标的待办时复用它。

        Args:
            project_id: 本次创作任务的编号。
            task_type: 待办类型，决定客户端要展示的操作。
            target_id: 本次待办对应的批次、稿件或成品组合编号。
            allowed_actions: 本次待办允许提交的操作列表。
            payload: 待办展示数据或本次用户提交的操作字段。
            conn: 可选的外层事务连接，用于和上游写入一起提交。

        Returns:
            供接口与工作流使用的待办字典。
        """
        async with self.transaction(conn) as tx:
            existing = await tx.execute(
                "SELECT * FROM review_tasks WHERE project_id = %s AND type = %s AND target_id = %s AND status = 'pending'",
                (project_id, task_type, target_id),
            )
            row = await existing.fetchone()
            if row:
                return self.serialize_task(row)
            task_id = new_id("todo")
            cursor = await tx.execute(
                "INSERT INTO review_tasks(id, project_id, type, target_id, allowed_actions, payload) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
                (task_id, project_id, task_type, target_id, Jsonb(allowed_actions), Jsonb(payload or {})),
            )
            row = await cursor.fetchone()
            await tx.execute(
                "UPDATE projects SET status = 'awaiting_decision', current_stage = %s, updated_at = now() WHERE id = %s",
                (task_type, project_id),
            )
            await tx.execute(
                "UPDATE workflow_runs SET status = 'waiting', updated_at = now() WHERE project_id = %s",
                (project_id,),
            )
            return self.serialize_task(row)

    @staticmethod
    def serialize_task(row: dict[str, Any]) -> dict[str, Any]:
        """把数据库待办整理成 API 可返回的格式。"""
        return {
            "id": row["id"],
            "task_id": row["id"],
            "type": row["type"],
            "target_id": row["target_id"],
            "allowed_actions": row["allowed_actions"],
            "status": row["status"],
            "payload": row["payload"],
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        }

    async def submit(
        self,
        project_id: str,
        task_id: str,
        action: str,
        payload: dict[str, Any],
        operator_id: str,
        validator: Validator | None = None,
    ) -> dict[str, Any]:
        """
        校验并登记人工决定，同时安排工作流恢复。

        在事务中锁定线程和待办，检查目标、操作权限及重复提交。
        决定、后台任务和项目状态一起提交，避免恢复任务丢失。

        Args:
            project_id: 本次创作任务的编号。
            task_id: 待办编号，用来定位这一次人工操作。
            action: 本次操作的名称。
            payload: 待办展示数据或本次用户提交的操作字段。
            operator_id: 由服务端确认的操作人编号。
            validator: 当前业务操作的异步校验函数，可省略。

        Returns:
            决定编号、后台任务编号、是否重复及接收状态。原样重交会返回原决定。
        """
        async with self.db.transaction() as conn:
            run = await conn.execute("SELECT thread_id FROM workflow_runs WHERE project_id = %s FOR UPDATE", (project_id,))
            run_row = await run.fetchone()
            require(run_row is not None, "project_not_found", "创作任务不存在", status_code=404)
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (run_row["thread_id"],))
            cursor = await conn.execute("SELECT * FROM review_tasks WHERE id = %s AND project_id = %s FOR UPDATE", (task_id, project_id))
            task = await cursor.fetchone()
            require(task is not None, "review_task_not_found", "待办不存在或不属于该任务", status_code=404)
            if task["status"] != "pending":
                old = await conn.execute("SELECT * FROM review_decisions WHERE review_task_id = %s", (task_id,))
                old_decision = await old.fetchone()
                # 网络重试可能把同一个决定再送一次，原样重交时返回原结果。
                if old_decision and old_decision["action"] == action and old_decision["payload"] == payload and old_decision["operator_id"] == operator_id:
                    job = await conn.execute(
                        "SELECT id FROM jobs WHERE payload->'decision'->>'decision_id' = %s ORDER BY created_at DESC LIMIT 1",
                        (old_decision["id"],),
                    )
                    job_row = await job.fetchone()
                    return {"decision_id": old_decision["id"], "job_id": job_row["id"] if job_row else None, "duplicate": True, "status": "already_accepted"}
                raise DomainError("stale_review_task", "该待办已处理，不能重复提交或沿用旧页面", details={"target_id": task["target_id"]})
            # 由选题、证据或发布服务检查具体内容，再核对待办是否允许该操作。
            normalized = await validator(conn, task) if validator else payload
            require(action in task["allowed_actions"], "action_not_allowed", "当前状态不允许此操作", details={"allowed_actions": task["allowed_actions"]})
            decision_id = new_id("decision")
            # 补齐恢复时所需的待办、决定和操作人编号，交给 Worker。
            resume_payload = {
                **normalized,
                "action": action,
                "decision_id": decision_id,
                "review_task_id": task_id,
                "operator_id": operator_id,
                "target_id": task["target_id"],
            }
            await conn.execute(
                "UPDATE review_tasks SET status = 'accepted', decided_at = now() WHERE id = %s", (task_id,)
            )
            await conn.execute(
                "INSERT INTO review_decisions(id, review_task_id, project_id, action, payload, operator_id) VALUES (%s, %s, %s, %s, %s, %s)",
                (decision_id, task_id, project_id, action, Jsonb(normalized), operator_id),
            )
            job_id = new_id("job")
            # 决定和恢复任务放在同一事务里，确保不会出现“决定存了但工作流没排队”。
            await conn.execute(
                "INSERT INTO jobs(id, project_id, thread_id, job_type, payload, dedupe_key) VALUES (%s, %s, %s, 'workflow', %s, %s)",
                (job_id, project_id, run_row["thread_id"], Jsonb({"action": "resume", "decision": resume_payload}), f"decision:{decision_id}"),
            )
            await conn.execute(
                "UPDATE projects SET status = 'queued', current_stage = %s, updated_at = now() WHERE id = %s",
                (f"resume_{task['type']}", project_id),
            )
            await conn.execute(
                "UPDATE workflow_runs SET status = 'queued', updated_at = now() WHERE project_id = %s",
                (project_id,),
            )
            return {"decision_id": decision_id, "job_id": job_id, "duplicate": False, "status": "queued"}

    async def history(self, project_id: str) -> list[dict[str, Any]]:
        """按时间读取项目的人工决定记录。"""
        return await self.db.fetch_all(
            "SELECT d.*, t.type, t.target_id FROM review_decisions d JOIN review_tasks t ON t.id = d.review_task_id "
            "WHERE d.project_id = %s ORDER BY d.created_at", (project_id,)
        )
