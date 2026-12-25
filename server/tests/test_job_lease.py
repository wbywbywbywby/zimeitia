"""Worker lease fencing and cleanup using short fake tasks."""

import asyncio
from types import SimpleNamespace

import pytest

from app.worker import execute_claimed_job


class FakeJobs:
    lease_seconds = 0.03

    def __init__(self, *, lose_lease=False):
        self.renew_count = 0
        self.completed = []
        self.failed = []
        self.lose_lease = lose_lease

    async def owns(self, job):
        return True

    async def renew(self, job):
        self.renew_count += 1
        return not self.lose_lease and job["attempts"] == 2

    async def complete(self, job):
        self.completed.append(job["attempts"])
        return job["attempts"] == 2

    async def fail(self, job, error):
        self.failed.append((job["attempts"], error))
        return job["attempts"] == 2


def make_runtime(execute, *, lose_lease=False):
    async def publish(_publication_id):
        return await execute()

    jobs = FakeJobs(lose_lease=lose_lease)
    runtime = SimpleNamespace(
        jobs=jobs,
        services=SimpleNamespace(publishing=SimpleNamespace(execute=publish)),
    )
    return runtime, jobs


def make_job(attempt=2):
    return {"id": "job-1", "job_type": "publication", "attempts": attempt,
            "max_attempts": 3, "payload": {"publication_id": "publication-1"},
            "thread_id": None, "project_id": None}


@pytest.mark.asyncio
async def test_long_job_renews_lease_and_stops_after_completion():
    async def long_work():
        await asyncio.sleep(0.12)

    runtime, jobs = make_runtime(long_work)
    assert await execute_claimed_job(runtime, make_job())
    renewals_at_end = jobs.renew_count
    assert renewals_at_end >= 2
    assert jobs.completed == [2]
    await asyncio.sleep(0.05)
    assert jobs.renew_count == renewals_at_end


@pytest.mark.asyncio
async def test_stale_worker_is_cancelled_and_cannot_complete_reclaimed_job():
    cancelled = asyncio.Event()

    async def work_until_cancelled():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    runtime, jobs = make_runtime(work_until_cancelled, lose_lease=True)
    assert not await execute_claimed_job(runtime, make_job(attempt=1))
    assert cancelled.is_set()
    assert jobs.completed == []
    assert jobs.failed == []


@pytest.mark.asyncio
async def test_work_exception_cleans_up_heartbeat_and_records_failure():
    async def failing_work():
        await asyncio.sleep(0.05)
        raise RuntimeError("simulated failure")

    runtime, jobs = make_runtime(failing_work)
    assert await execute_claimed_job(runtime, make_job(), raise_on_failure=False)
    renewals_at_end = jobs.renew_count
    assert renewals_at_end >= 1
    assert jobs.failed and jobs.failed[0][0] == 2
    await asyncio.sleep(0.05)
    assert jobs.renew_count == renewals_at_end
