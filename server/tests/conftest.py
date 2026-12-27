import os
from collections.abc import AsyncIterator

import psycopg
import httpx
import pytest

from app import DB_LOOP_FACTORY
from app.bootstrap import Runtime, create_runtime
from app.config import Settings
from app.main import app
from app.worker import execute_claimed_job


def pytest_asyncio_loop_factories():
    if DB_LOOP_FACTORY is not None:
        return {"selector": DB_LOOP_FACTORY}
    return None


TEST_BRIEF = {
    "brand_config_version": "brand-v1",
    "species": "猫",
    "audience": "第一次养猫的运营读者",
    "requirements": "第一次带猫出门，航空箱里该放什么",
}
TEST_DSN = os.getenv("TEST_DATABASE_URL")


async def drain_worker(runtime: Runtime, *, max_jobs: int = 100, types: set[str] | None = None) -> int:
    completed = 0
    for _ in range(max_jobs):
        job = await runtime.jobs.claim(job_type=next(iter(types)) if types and len(types) == 1 else None)
        if not job:
            return completed
        if await execute_claimed_job(runtime, job):
            completed += 1
    raise AssertionError("job queue did not drain")


@pytest.fixture
async def runtime(tmp_path) -> AsyncIterator[Runtime]:
    if not TEST_DSN:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")
    async with await psycopg.AsyncConnection.connect(TEST_DSN) as connection:
        cursor = await connection.execute("SELECT current_database()")
        if (await cursor.fetchone())[0] != "zimeitiai_test":
            pytest.fail("集成测试仅允许清理专用数据库 zimeitiai_test")
    settings = Settings(database_dsn=TEST_DSN, storage_path=tmp_path / "storage", llm_provider="local", publisher_provider="test",
                        DASHSCOPE_API_KEY="")
    runtime = await create_runtime(settings)
    await runtime.db.execute("TRUNCATE brands CASCADE")
    await runtime.db.execute("TRUNCATE checkpoints, checkpoint_writes, checkpoint_blobs CASCADE")
    try:
        yield runtime
    finally:
        await runtime.close()


@pytest.fixture
async def client(runtime: Runtime) -> AsyncIterator[httpx.AsyncClient]:
    app.state.runtime = runtime
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers={"X-Operator-Id": "test-operator"}) as client:
        yield client


async def create_project(client: httpx.AsyncClient, **brief_overrides) -> str:
    brief = {**TEST_BRIEF, **brief_overrides}
    response = await client.post("/api/v1/projects", json={"brand_name": "验收品牌", "brief": brief})
    assert response.status_code == 202, response.text
    return response.json()["project_id"]


async def progress(client: httpx.AsyncClient, project_id: str) -> dict:
    response = await client.get(f"/api/v1/projects/{project_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def select_first_topic(client: httpx.AsyncClient, runtime: Runtime, project_id: str) -> None:
    state = await progress(client, project_id)
    task = state["pending_action"]
    batches = (await client.get(f"/api/v1/projects/{project_id}/topics")).json()["items"]
    batch = next(batch for batch in batches if batch["id"] == task["target_id"])
    response = await client.post(
        f"/api/v1/projects/{project_id}/topics/{task['id']}/decision",
        json={"action": "select", "batch_id": batch["id"], "topic_id": batch["topics"][0]["id"]},
    )
    assert response.status_code == 202, response.text
    await drain_worker(runtime)


async def approve_current(client: httpx.AsyncClient, runtime: Runtime, project_id: str) -> None:
    state = await progress(client, project_id)
    task = state["pending_action"]
    draft = state["latest_manuscript"]
    response = await client.post(
        f"/api/v1/projects/{project_id}/drafts/{task['id']}/decision",
        json={"action": "approve", "draft_version_id": draft["id"], "source_set_id": draft["source_set_id"]},
    )
    assert response.status_code == 202, response.text
    await drain_worker(runtime)


async def reach_preview(client: httpx.AsyncClient, runtime: Runtime, project_id: str) -> dict:
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project_id)
    await approve_current(client, runtime, project_id)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "release_preview", state
    return state

