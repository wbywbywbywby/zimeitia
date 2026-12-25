"""
后台任务执行入口。

Worker 轮询 PostgreSQL 的 jobs 表。工作流任务负责开始、恢复和重新预览，
自动发布任务负责单个渠道的发送和回执处理。
"""

import argparse
import asyncio
import logging

from app.bootstrap import create_runtime


logger = logging.getLogger(__name__)


class LeaseLostError(RuntimeError):
    """Raised when this Worker no longer owns its claimed job generation."""


async def _run_job(runtime, job) -> None:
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


async def _renew_while_running(runtime, job, stop: asyncio.Event) -> None:
    interval = runtime.jobs.lease_seconds / 3
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            return
        except TimeoutError:
            pass
        try:
            renewed = await runtime.jobs.renew(job)
        except Exception:
            logger.exception("job lease renewal failed for job %s attempt %s", job["id"], job["attempts"])
            raise LeaseLostError(f"无法续租任务 {job['id']}") from None
        if not renewed:
            logger.error("job lease ownership lost for job %s attempt %s", job["id"], job["attempts"])
            raise LeaseLostError(f"任务 {job['id']} 已由其他 Worker 重新领取")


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
    if not await runtime.jobs.owns(job):
        return False

    stop_heartbeat = asyncio.Event()
    work_task = asyncio.create_task(_run_job(runtime, job))
    heartbeat_task = asyncio.create_task(_renew_while_running(runtime, job, stop_heartbeat))
    try:
        done, _ = await asyncio.wait(
            {work_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED
        )
        if heartbeat_task in done:
            await heartbeat_task
            return False

        await work_task
        if not await runtime.jobs.complete(job):
            logger.warning("job completion rejected for stale claim %s attempt %s", job["id"], job["attempts"])
            return False
        print(f"completed {job['job_type']} job {job['id']}", flush=True)
        return True
    except LeaseLostError:
        if not work_task.done():
            work_task.cancel()
            await asyncio.gather(work_task, return_exceptions=True)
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
    finally:
        stop_heartbeat.set()
        if not heartbeat_task.done():
            heartbeat_task.cancel()
        if not work_task.done():
            work_task.cancel()
        await asyncio.gather(heartbeat_task, work_task, return_exceptions=True)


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
