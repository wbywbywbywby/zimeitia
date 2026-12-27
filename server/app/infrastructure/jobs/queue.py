"""
基于 PostgreSQL 的任务队列。

API 登记任务，Worker 领取并执行。领取和完成是独立步骤，执行时还会再核对领取次数。
"""

from datetime import timedelta
from typing import Any

from app.core.ids import utcnow
from app.infrastructure.database import Database


WORKFLOW_THREAD_LOCK_NAMESPACE = 0x5A4D5746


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
            标为 running 且已增加尝试次数的任务。无可领任务或选中任务已达上限时返回 None。
        """
        type_filter = "AND job_type = %s" if job_type else ""
        params: tuple[Any, ...] = (self.lease_seconds, job_type) if job_type else (self.lease_seconds,)
        async with self.db.transaction() as conn:
            # SKIP LOCKED 让多个 Worker 各领各的任务；卡住的任务过租期后也能重新领取。
            cursor = await conn.execute(
                f"SELECT * FROM jobs WHERE ((status = 'queued' AND run_at <= now()) "
                f"OR (status = 'running' AND locked_at < now() - make_interval(secs => %s))) {type_filter} "
                "AND (job_type <> 'workflow' OR NOT EXISTS ("
                "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                "AND classid = %s::oid AND objid = ((hashtext(jobs.thread_id)::bigint) & 4294967295)::oid "
                "AND objsubid = 2)) "
                f"ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1",
                (*params, WORKFLOW_THREAD_LOCK_NAMESPACE),
            )
            job = await cursor.fetchone()
            if not job:
                return None
            if job["attempts"] >= job["max_attempts"]:
                await conn.execute("UPDATE jobs SET status = 'failed', last_error = '超过最大执行次数', updated_at = now() WHERE id = %s", (job["id"],))
                return None
            cursor = await conn.execute(
                "UPDATE jobs SET status = 'running', locked_at = now(), attempts = attempts + 1, updated_at = now() WHERE id = %s RETURNING *",
                (job["id"],),
            )
            return await cursor.fetchone()

    async def owns(self, job: dict[str, Any]) -> bool:
        """Check the fencing generation without holding a transaction during work."""
        row = await self.db.fetch_one(
            "SELECT id FROM jobs WHERE id = %s AND attempts = %s AND status = 'running'",
            (job["id"], job["attempts"]),
        )
        return row is not None

    async def renew(self, job: dict[str, Any]) -> bool:
        """Renew only the active claim generation. Attempts is its monotonic fencing token."""
        changed = await self.db.execute(
            "UPDATE jobs SET locked_at = now(), updated_at = now() "
            "WHERE id = %s AND attempts = %s AND status = 'running'",
            (job["id"], job["attempts"]),
        )
        return changed == 1

    async def complete(self, job: dict[str, Any], *, conn=None) -> bool:
        """
        标记任务成功并释放租约。

        Args:
            job: 当前领取记录，attempts 用于拒绝旧 Worker。
            conn: 可选的当前执行事务连接，省略时通过数据库对象更新。
        """
        changed = await (conn or self.db).execute(
            "UPDATE jobs SET status = 'succeeded', locked_at = NULL, updated_at = now() "
            "WHERE id = %s AND attempts = %s AND status = 'running'",
            (job["id"], job["attempts"]),
        )
        return changed == 1

    async def fail(self, job: dict[str, Any], error: str, *, conn=None) -> bool:
        """
        保存错误信息。未达上限时延迟重试，等待时间随尝试次数增加，最多 30 秒。

        Args:
            job: 已领取的后台任务及其执行次数。
            error: 本次执行的错误说明。
            conn: 可选的当前执行事务连接，省略时通过数据库对象更新。
        """
        retry = job["attempts"] < job["max_attempts"]
        # 失败后稍等再试，等待时间逐步变长，避免故障时不停撞同一个服务。
        changed = await (conn or self.db).execute(
            "UPDATE jobs SET status = %s, run_at = %s, locked_at = NULL, last_error = %s, updated_at = now() "
            "WHERE id = %s AND attempts = %s AND status = 'running'",
            ("queued" if retry else "failed", utcnow() + timedelta(seconds=min(30, 2 ** job["attempts"])),
             error, job["id"], job["attempts"]),
        )
        return changed == 1
