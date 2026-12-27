"""
基于 PostgreSQL 的任务队列。

API 登记任务，Worker 领取并执行。领取和完成是独立步骤，执行时还会再核对领取次数。
"""

from typing import Any

from psycopg.types.json import Jsonb

from app.core.ids import new_id
from app.infrastructure.database import Database


WORKFLOW_THREAD_LOCK_NAMESPACE = 0x5A4D5746


async def try_workflow_thread_lock(conn, thread_id: str) -> bool:
    """尝试锁定工作流线程，事务结束时自动释放。"""
    cursor = await conn.execute(
        "SELECT pg_try_advisory_xact_lock(%s::int4, hashtext(%s)) AS locked",
        (WORKFLOW_THREAD_LOCK_NAMESPACE, thread_id),
    )
    return (await cursor.fetchone())["locked"]


async def enqueue(conn, project_id, job_type, payload, dedupe_key, *, thread_id=None) -> str:
    """用调用方的事务登记任务，与对应的业务变更一起提交。"""
    job_id = new_id("job")
    await conn.execute(
        "INSERT INTO jobs(id, project_id, thread_id, job_type, payload, dedupe_key) VALUES (%s, %s, %s, %s, %s, %s)",
        (job_id, project_id, thread_id, job_type, Jsonb(payload), dedupe_key),
    )
    return job_id


class JobQueue:
    def __init__(self, db: Database, lease_seconds: int = 300) -> None:
        """
        绑定任务存储及超时重领参数。

        Args:
            db: 业务数据库访问对象。
            lease_seconds: 运行中任务允许再次领取前的租期秒数。
        """
        self.db = db
        self.lease_seconds = lease_seconds

    async def claim(self, job_type: str | None = None) -> dict[str, Any] | None:
        """
        领取一条可执行的队列记录。

        查找已到执行时间的任务或超过租期的运行中任务。跳过其他事务已锁定的记录。

        Args:
            job_type: 可选任务类型，省略时领取任一类型。

        Returns:
            标为 running 且已增加尝试次数的任务。已达上限的任务收尾后继续领取，无可领任务时返回 None。
        """
        type_filter = "AND job_type = %s" if job_type else ""
        params: tuple[Any, ...] = (self.lease_seconds, job_type) if job_type else (self.lease_seconds,)
        busy_jobs = []
        while True:
            async with self.db.transaction() as conn:
                # SKIP LOCKED 让多个 Worker 各领各的任务；卡住的任务过租期后也能重新领取。
                # 同一线程先恢复较早的任务，避免后来的人工决定抢在旧检查点恢复前执行。
                cursor = await conn.execute(
                    "SELECT * FROM jobs WHERE ((status = 'queued' AND run_at <= now()) "
                    f"OR (status = 'running' AND locked_at < now() - make_interval(secs => %s))) {type_filter} "
                    "AND id <> ALL(%s::text[]) AND (job_type <> 'workflow' OR NOT EXISTS ("
                    "SELECT 1 FROM jobs older WHERE older.job_type = 'workflow' AND older.thread_id = jobs.thread_id "
                    "AND older.status IN ('queued', 'running') AND (older.created_at, older.id) < (jobs.created_at, jobs.id))) "
                    "ORDER BY created_at, id FOR UPDATE SKIP LOCKED LIMIT 1",
                    (*params, busy_jobs),
                )
                job = await cursor.fetchone()
                if not job:
                    return None
                # 正在写检查点的线程不能被其他 Worker 重新领取。
                if job["job_type"] == "workflow" and not await try_workflow_thread_lock(conn, job["thread_id"]):
                    busy_jobs.append(job["id"])
                    continue
                if job["attempts"] >= job["max_attempts"]:
                    error = "任务租约已过期，超过最大执行次数" if job["status"] == "running" else "超过最大执行次数"
                    await self._record_failure(conn, job, error)
                    continue
                cursor = await conn.execute(
                    "UPDATE jobs SET status = 'running', locked_at = now(), attempts = attempts + 1, "
                    "updated_at = now() WHERE id = %s RETURNING *", (job["id"],),
                )
                return await cursor.fetchone()

    async def renew(self, job: dict[str, Any]) -> bool:
        """只为仍在运行且领取次数匹配的任务续租。"""
        changed = await self.db.execute(
            "UPDATE jobs SET locked_at = now(), updated_at = now() "
            "WHERE id = %s AND attempts = %s AND status = 'running'",
            (job["id"], job["attempts"]),
        )
        return changed == 1

    async def complete(self, job: dict[str, Any]) -> bool:
        """
        标记任务成功，释放租约并清除失效的错误记录。

        Args:
            job: 当前领取记录，attempts 用于拒绝旧 Worker。
        """
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "UPDATE jobs SET status = 'succeeded', locked_at = NULL, last_error = NULL, updated_at = now() "
                "WHERE id = %s AND attempts = %s AND status = 'running'",
                (job["id"], job["attempts"]),
            )
            if cursor.rowcount == 0:
                return False
            if job["job_type"] == "workflow":
                await conn.execute(
                    "UPDATE workflow_runs SET last_error = NULL, updated_at = now() "
                    "WHERE project_id = %s AND thread_id = %s AND last_error IS NOT NULL",
                    (job["project_id"], job["thread_id"]),
                )
            return True

    async def fail(self, job: dict[str, Any], error: str) -> bool:
        """
        保存错误信息。未达上限时延迟重试，等待时间随尝试次数增加，最多 30 秒。

        Args:
            job: 已领取的后台任务及其执行次数。
            error: 本次执行的错误说明。
        """
        async with self.db.transaction() as conn:
            return await self._record_failure(conn, job, error)

    async def _record_failure(self, conn, job, error) -> bool:
        retry = job["attempts"] < job["max_attempts"]
        # 失败后稍等再试，等待时间逐步变长，避免故障时不停撞同一个服务。
        delay = min(30, 2 ** min(5, job["attempts"])) if retry else 0
        cursor = await conn.execute(
            "UPDATE jobs SET status = %s, run_at = now() + make_interval(secs => %s), "
            "locked_at = NULL, last_error = %s, updated_at = now() "
            "WHERE id = %s AND attempts = %s AND status = %s",
            ("queued" if retry else "failed", delay, error, job["id"], job["attempts"], job["status"]),
        )
        if cursor.rowcount == 0:
            return False
        if not retry and job["job_type"] == "workflow":
            await self._fail_workflow(conn, job, error)
        return True

    async def _fail_workflow(self, conn, job, error) -> None:
        """
        把失败状态写入项目和工作流运行记录，供进度查询使用。

        Args:
            conn: 记录任务最终失败的同一事务。
            job: 当前已耗尽重试次数的任务，包含项目和线程编号。
            error: 本次执行的错误说明。
        """
        await conn.execute(
            "SELECT 1 FROM workflow_runs WHERE project_id = %s AND thread_id = %s FOR UPDATE",
            (job["project_id"], job["thread_id"]),
        )
        cursor = await conn.execute(
            "UPDATE workflow_runs SET status = 'failed', last_error = %s, updated_at = now() "
            "WHERE project_id = %s AND thread_id = %s AND NOT EXISTS ("
            "SELECT 1 FROM jobs newer WHERE newer.job_type = 'workflow' AND newer.thread_id = %s "
            "AND newer.status <> 'cancelled' AND (newer.created_at, newer.id) > (%s, %s))",
            (error, job["project_id"], job["thread_id"], job["thread_id"], job["created_at"], job["id"]),
        )
        if cursor.rowcount:
            await conn.execute(
                "UPDATE projects SET status = 'failed', current_stage = 'workflow_failed', updated_at = now() WHERE id = %s",
                (job["project_id"],),
            )
