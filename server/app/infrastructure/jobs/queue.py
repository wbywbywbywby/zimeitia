from datetime import timedelta
from typing import Any

from app.core.ids import utcnow
from app.infrastructure.database import Database


class JobQueue:
    def __init__(self, db: Database, lease_seconds: int = 300) -> None:
        """执行“__init__”这一步业务逻辑。"""
        self.db = db
        self.lease_seconds = lease_seconds

    async def claim(self, job_type: str | None = None) -> dict[str, Any] | None:
        """原子领取一条可运行任务，并增加执行次数。"""
        type_filter = "AND job_type = %s" if job_type else ""
        params: tuple[Any, ...] = (self.lease_seconds, job_type) if job_type else (self.lease_seconds,)
        async with self.db.transaction() as conn:
            # SKIP LOCKED 让多个 Worker 各领各的任务；卡住的任务过租期后也能重新领取。
            cursor = await conn.execute(
                f"SELECT * FROM jobs WHERE ((status = 'queued' AND run_at <= now()) "
                f"OR (status = 'running' AND locked_at < now() - make_interval(secs => %s))) {type_filter} "
                f"ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1",
                params,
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

    async def complete(self, job_id: str, *, conn=None) -> None:
        """把任务标记为成功并释放租约。"""
        await (conn or self.db).execute("UPDATE jobs SET status = 'succeeded', locked_at = NULL, updated_at = now() WHERE id = %s", (job_id,))

    async def fail(self, job: dict[str, Any], error: str, *, conn=None) -> None:
        """记录失败原因，安排稍后重试或标记最终失败。"""
        retry = job["attempts"] < job["max_attempts"]
        # 失败后稍等再试，等待时间逐步变长，避免故障时不停撞同一个服务。
        await (conn or self.db).execute(
            "UPDATE jobs SET status = %s, run_at = %s, locked_at = NULL, last_error = %s, updated_at = now() WHERE id = %s",
            ("queued" if retry else "failed", utcnow() + timedelta(seconds=min(30, 2 ** job["attempts"])), error, job["id"]),
        )
"""从数据库领取后台任务，并安全地标记任务结果。"""

