import asyncio

import psycopg
import pytest

from app import worker
from app.infrastructure.jobs.queue import WORKFLOW_THREAD_LOCK_NAMESPACE
from conftest import create_project


async def test_claim_skips_locked_negative_hash_workflow(client, runtime):
    project_id = await create_project(client)
    row = await runtime.db.fetch_one(
        "SELECT 'negative-hash-' || n AS thread_id FROM generate_series(1, 100) AS n "
        "WHERE hashtext('negative-hash-' || n) < 0 LIMIT 1"
    )
    thread_id = row["thread_id"]
    job = await runtime.db.fetch_one(
        "UPDATE jobs SET thread_id = %s WHERE project_id = %s RETURNING id", (thread_id, project_id)
    )
    await runtime.db.execute(
        "INSERT INTO jobs(id, project_id, thread_id, job_type) VALUES ('test-publication', %s, %s, 'publication')",
        (project_id, thread_id),
    )
    lock_key = (WORKFLOW_THREAD_LOCK_NAMESPACE, thread_id)
    async with await psycopg.AsyncConnection.connect(runtime.settings.database_dsn, autocommit=True) as conn:
        await conn.execute("SELECT pg_advisory_lock(%s::int4, hashtext(%s))", lock_key)
        try:
            assert await runtime.jobs.claim(job_type="workflow") is None
            assert (await runtime.jobs.claim())["id"] == "test-publication"
        finally:
            await conn.execute("SELECT pg_advisory_unlock(%s::int4, hashtext(%s))", lock_key)
    assert (await runtime.jobs.claim())["id"] == job["id"]


@pytest.mark.parametrize(
    ("outcome", "status"), [("success", "succeeded"), ("error", "queued"), ("cancelled", "running")]
)
async def test_worker_releases_workflow_thread_lock(client, runtime, monkeypatch, outcome, status):
    await create_project(client)
    job = await runtime.jobs.claim()
    lock_key = (WORKFLOW_THREAD_LOCK_NAMESPACE, job["thread_id"])
    entered = asyncio.Event()

    async with await psycopg.AsyncConnection.connect(runtime.settings.database_dsn, autocommit=True) as conn:
        async def run_job(_runtime, _job):
            cursor = await conn.execute("SELECT pg_try_advisory_lock(%s::int4, hashtext(%s))", lock_key)
            assert (await cursor.fetchone()) == (False,)
            entered.set()
            if outcome == "error":
                raise RuntimeError("simulated workflow failure")
            if outcome == "cancelled":
                await asyncio.Future()

        monkeypatch.setattr(worker, "_run_job", run_job)
        if outcome == "cancelled":
            task = asyncio.create_task(worker.execute_claimed_job(runtime, job))
            try:
                await asyncio.wait_for(entered.wait(), timeout=10)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        elif outcome == "error":
            with pytest.raises(RuntimeError, match="simulated workflow failure"):
                await worker.execute_claimed_job(runtime, job)
        else:
            assert await worker.execute_claimed_job(runtime, job)

        cursor = await conn.execute("SELECT pg_try_advisory_lock(%s::int4, hashtext(%s))", lock_key)
        assert (await cursor.fetchone()) == (True,)
        await conn.execute("SELECT pg_advisory_unlock(%s::int4, hashtext(%s))", lock_key)

    row = await runtime.db.fetch_one("SELECT status FROM jobs WHERE id = %s", (job["id"],))
    assert row["status"] == status
    if outcome == "cancelled":
        await runtime.db.execute("UPDATE jobs SET locked_at = now() - interval '1 hour' WHERE id = %s", (job["id"],))
        recovered = await runtime.jobs.claim()
        assert recovered["id"] == job["id"] and recovered["attempts"] == job["attempts"] + 1
        assert not await runtime.jobs.complete(job)
