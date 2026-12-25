"""
后台任务执行入口。

Worker 轮询 PostgreSQL 的 jobs 表。工作流任务负责开始、恢复和重新预览，
自动发布任务负责单个渠道的发送和回执处理。
"""

import argparse
import asyncio

from app.bootstrap import create_runtime


async def execute_claimed_job(runtime, job, *, raise_on_failure: bool = True) -> bool:
    """
    执行一条已领取的任务。

    先核对领取次数并锁定记录，同一工作流线程串行执行。失败时由队列决定是否重试。

    Args:
        runtime: 当前进程的运行环境。
        job: 已领取的后台任务及其执行次数。
        raise_on_failure: 记录任务失败后是否继续向调用方抛出异常。

    Returns:
        已处理该次领取返回 True，领取记录过期则返回 False。任务失败且要求抛错时传播原异常。
    """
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
    # 在事务提交后再向外抛错，确保失败状态或重试安排已经保存。
    if failure is not None:
        raise failure
    return True


async def run_worker(*, once: bool = False, drain: bool = False) -> None:
    """
    启动后台轮询并在退出时关闭运行环境。

    默认持续运行。命令行可通过 --once 或 --drain 限制执行范围。

    Args:
        once: 是否只处理一次成功领取的任务。
        drain: 是否在没有可领取任务时退出。
    """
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
