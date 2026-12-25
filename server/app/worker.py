import argparse
import asyncio

from app.bootstrap import create_runtime


async def execute_claimed_job(runtime, job, *, raise_on_failure: bool = True) -> bool:
    """执行已领取的工作流任务或平台发布任务。"""
    failure = None
    async with runtime.db.transaction() as conn:
        # 领取记录中的尝试次数也要匹配，过期 Worker 就不能再执行这条任务。
        cursor = await conn.execute(
            "SELECT id FROM jobs WHERE id = %s AND attempts = %s AND status = 'running' FOR UPDATE",
            (job["id"], job["attempts"]),
        )
        if not await cursor.fetchone():
            return False
        if job["thread_id"]:
            # 同一工作流一次只让一个 Worker 操作，避免状态被两份进程同时改写。
            await conn.execute("SELECT pg_advisory_xact_lock(1, hashtext(%s))", (job["thread_id"],))
        try:
            if job["job_type"] == "workflow":
                project = await runtime.db.fetch_one("SELECT brief FROM projects WHERE id = %s", (job["project_id"],))
                payload = job["payload"]
                if payload["action"] == "start":
                    await runtime.runner.start(job["project_id"], job["thread_id"], project["brief"])
                elif payload["action"] == "restart_preview":
                    await runtime.runner.restart_preview(job["project_id"], job["thread_id"], payload["release_id"])
                else:
                    await runtime.runner.resume(job["project_id"], job["thread_id"], payload["decision"])
            elif job["job_type"] == "publication":
                await runtime.services.publishing.execute(job["payload"]["publication_id"])
            else:
                raise ValueError(f"Unknown job type: {job['job_type']}")
            await runtime.jobs.complete(job["id"], conn=conn)
            print(f"completed {job['job_type']} job {job['id']}", flush=True)
        except Exception as exc:
            await runtime.jobs.fail(job, str(exc), conn=conn)
            print(f"job {job['id']} failed: {exc}", flush=True)
            if raise_on_failure:
                failure = exc
    if failure is not None:
        raise failure
    return True


async def run_worker(*, once: bool = False, drain: bool = False) -> None:
    """持续领取和处理后台任务，直到按配置退出。"""
    runtime = await create_runtime()
    print("worker started; polling PostgreSQL jobs", flush=True)
    try:
        while True:
            job = await runtime.jobs.claim()
            if not job:
                if once or drain:
                    return
                await asyncio.sleep(runtime.settings.worker_poll_seconds)
                continue
            if not await execute_claimed_job(runtime, job, raise_on_failure=once or drain):
                continue
            if once:
                return
    finally:
        await runtime.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Pet media background worker")
    parser.add_argument("--once", action="store_true", help="claim at most one job")
    parser.add_argument("--drain", action="store_true", help="process queued jobs until the queue is empty")
    args = parser.parse_args()
    asyncio.run(run_worker(once=args.once, drain=args.drain))
"""后台 Worker 领取任务，并驱动工作流或渠道发布。"""

