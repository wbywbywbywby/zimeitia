"""Worker lease fencing and cleanup using short fake tasks."""

import asyncio
from types import SimpleNamespace

import pytest

from app.core.services import automatic
from app.worker import execute_claimed_job


class FakeJobs:
    lease_seconds = 0.03

    def __init__(self, *, lose_lease=False):
        self.renew_count = 0
        self.completed = []
        self.failed = []
        self.lose_lease = lose_lease

    async def renew(self, job):
        self.renew_count += 1
        return job["attempts"] == 2 and (not self.lose_lease or self.renew_count == 1)

    async def complete(self, job):
        self.completed.append(job["attempts"])
        return job["attempts"] == 2

    async def fail(self, job, error):
        self.failed.append((job["attempts"], error))
        return job["attempts"] == 2


def make_runtime(monkeypatch, execute, *, lose_lease=False):
    async def publish(_service, _publication_id):
        return await execute()

    monkeypatch.setattr(automatic, "execute", publish)
    jobs = FakeJobs(lose_lease=lose_lease)
    runtime = SimpleNamespace(
        jobs=jobs,
        services=SimpleNamespace(publishing=SimpleNamespace()),
    )
    return runtime, jobs


def make_job(attempt=2):
    return {"id": "job-1", "job_type": "publication", "attempts": attempt,
            "max_attempts": 3, "payload": {"publication_id": "publication-1"},
            "thread_id": None, "project_id": None}


@pytest.mark.asyncio
async def test_long_job_renews_lease_and_stops_after_completion(monkeypatch):
    async def long_work():
        await asyncio.sleep(2.2)

    runtime, jobs = make_runtime(monkeypatch, long_work)
    assert await execute_claimed_job(runtime, make_job())
    renewals_at_end = jobs.renew_count
    assert renewals_at_end >= 2
    assert jobs.completed == [2]
    await asyncio.sleep(1.05)
    assert jobs.renew_count == renewals_at_end


@pytest.mark.asyncio
async def test_stale_worker_is_cancelled_and_cannot_complete_reclaimed_job(monkeypatch):
    cancelled = asyncio.Event()

    async def work_until_cancelled():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    runtime, jobs = make_runtime(monkeypatch, work_until_cancelled, lose_lease=True)
    assert not await execute_claimed_job(runtime, make_job())
    assert cancelled.is_set()
    assert jobs.completed == []
    assert jobs.failed == []


@pytest.mark.asyncio
async def test_work_exception_cleans_up_heartbeat_and_records_failure(monkeypatch):
    async def failing_work():
        await asyncio.sleep(1.2)
        raise RuntimeError("simulated failure")

    runtime, jobs = make_runtime(monkeypatch, failing_work)
    assert await execute_claimed_job(runtime, make_job(), raise_on_failure=False)
    renewals_at_end = jobs.renew_count
    assert renewals_at_end >= 1
    assert jobs.failed and jobs.failed[0][0] == 2
    await asyncio.sleep(1.05)
    assert jobs.renew_count == renewals_at_end


@pytest.mark.parametrize("max_attempts", [1, 2])
async def test_abandoned_workflow_claim_is_fenced_and_recovered(client, runtime, max_attempts):
    from conftest import create_project, progress

    project_id = await create_project(client)
    await runtime.db.execute("UPDATE jobs SET max_attempts = %s WHERE project_id = %s", (max_attempts, project_id))
    old_job = await runtime.jobs.claim()
    await runtime.db.execute("UPDATE jobs SET locked_at = now() - interval '1 hour' WHERE id = %s", (old_job["id"],))
    another_project = await create_project(client)

    next_job = await runtime.jobs.claim()
    assert not await runtime.jobs.complete(old_job)
    assert not await runtime.jobs.fail(old_job, "旧 Worker 的错误")
    if max_attempts == 1:
        assert next_job["project_id"] == another_project
        failed = await runtime.services.projects.get_job(old_job["id"])
        assert failed["status"] == "failed" and failed["locked_at"] is None
        state = await progress(client, project_id)
        assert state["status"] == state["workflow_status"] == "failed"
        assert state["last_error"] == failed["last_error"]
        assert "租约已过期" in state["last_error"]
        return

    assert next_job["id"] == old_job["id"] and next_job["attempts"] == 2
    assert not await execute_claimed_job(runtime, old_job)
    assert not await runtime.services.topics.list_batches(project_id)
    assert await execute_claimed_job(runtime, next_job)
    state = await progress(client, project_id)
    assert state["status"] == "awaiting_decision"
    assert state["workflow_status"] == "waiting"
    assert state["last_error"] is None
