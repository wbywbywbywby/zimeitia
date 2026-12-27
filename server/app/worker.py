"""
后台任务执行入口。

Worker 轮询 PostgreSQL 的 jobs 表。工作流任务负责开始、恢复和重新预览，
自动发布任务负责单个渠道的发送和回执处理。
"""

import argparse
import asyncio
import logging
from contextlib import asynccontextmanager, nullcontext

from app import DB_LOOP_FACTORY
from app.bootstrap import create_runtime
from app.core.services import automatic
from app.infrastructure.jobs.queue import try_workflow_thread_lock


logger = logging.getLogger(__name__)


async def _run_job(runtime, job) -> None:
    payload = job["payload"]
    if job["job_type"] == "workflow":
        project_id, thread_id = job["project_id"], job["thread_id"]
        if payload["action"] == "start":
            state = payload.get("state")
            source = state or await runtime.db.fetch_one("SELECT brief FROM projects WHERE id = %s", (project_id,))
            await runtime.runner.start(project_id, thread_id, source["brief"], state)
        elif payload["action"] == "restart_preview":
            await runtime.runner.restart_preview(project_id, thread_id, payload["release_id"])
        else:
            await runtime.runner.resume(project_id, thread_id, payload["decision"])
    elif job["job_type"] == "publication":
        await automatic.execute(runtime.services.publishing, payload["publication_id"])
    else:
        raise ValueError(f"Unknown job type: {job['job_type']}")


async def _renew_while_running(runtime, job) -> None:
    interval = max(1.0, runtime.jobs.lease_seconds / 3)
    while True:
        await asyncio.sleep(interval)
        if not await runtime.jobs.renew(job):
            return


@asynccontextmanager
async def _workflow_thread_lock(db, thread_id):
    # PostgreSQL 在事务结束或连接中断时释放线程锁。
    async with db.transaction() as conn:
        yield await try_workflow_thread_lock(conn, thread_id)


async def execute_claimed_job(runtime, job, *, raise_on_failure: bool = True) -> bool:
    """
    执行一条已领取的任务。

    核对领取次数，同一工作流线程在持锁后检查并串行执行。失败时由队列决定是否重试。

    Args:
        runtime: 当前进程的运行环境。
        job: 已领取的后台任务及其执行次数。
        raise_on_failure: 记录任务失败后是否继续向调用方抛出异常。

    Returns:
        已处理该次领取返回 True，领取记录过期则返回 False。任务失败且要求抛错时传播原异常。
    """
    lock = _workflow_thread_lock(runtime.db, job["thread_id"]) if job["job_type"] == "workflow" else nullcontext(True)
    async with lock as locked:
        # 领取与执行之间可能发生重领，首次续租成功后才能启动业务操作。
        if not locked or not await runtime.jobs.renew(job):
            return False
        return await _execute_owned_job(runtime, job, raise_on_failure)


async def _run_with_heartbeat(runtime, job) -> bool:
    """任一协程结束时清理另一方，失去租约时停止业务操作。"""
    work_task = asyncio.create_task(_run_job(runtime, job))
    heartbeat_task = asyncio.create_task(_renew_while_running(runtime, job))
    try:
        done, _ = await asyncio.wait({work_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED)
        if heartbeat_task in done:
            error = heartbeat_task.exception()
            logger.warning("job lease lost for %s attempt %s", job["id"], job["attempts"], exc_info=error)
            return False
        await work_task
        return True
    finally:
        heartbeat_task.cancel()
        work_task.cancel()
        await asyncio.gather(heartbeat_task, work_task, return_exceptions=True)


async def _execute_owned_job(runtime, job, raise_on_failure: bool) -> bool:
    try:
        if not await _run_with_heartbeat(runtime, job):
            return False
    except Exception as exc:
        updated = await runtime.jobs.fail(job, str(exc))
        if not updated:
            logger.warning("failure update rejected for stale claim %s attempt %s", job["id"], job["attempts"])
            return False
        print(f"job {job['id']} failed: {exc}", flush=True)
        if raise_on_failure:
            raise
        return True
    if not await runtime.jobs.complete(job):
        logger.warning("job completion rejected for stale claim %s attempt %s", job["id"], job["attempts"])
        return False
    print(f"completed {job['job_type']} job {job['id']}", flush=True)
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
            if job:
                if await execute_claimed_job(runtime, job, raise_on_failure=once or drain) and once:
                    return
            elif once or drain:
                return
            else:
                await asyncio.sleep(runtime.settings.worker_poll_seconds)
    finally:
        await runtime.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Pet media background worker")
    parser.add_argument("--once", action="store_true", help="claim at most one job")
    parser.add_argument("--drain", action="store_true", help="process queued jobs until the queue is empty")
    args = parser.parse_args()
    asyncio.run(run_worker(once=args.once, drain=args.drain), loop_factory=DB_LOOP_FACTORY)
