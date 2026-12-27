from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.runner import WorkflowRunner
from app.core.state import AgentState, initial_state


async def test_resume_checkpoint_with_legacy_publication_ids(client, runtime, monkeypatch):
    from app.core import graph
    from conftest import progress, select_first_topic, TEST_BRIEF

    class LegacyState(AgentState, total=False):
        publication_ids: dict[str, str]

    project = await runtime.services.projects.create(TEST_BRIEF, "旧版项目")
    project_id = project["project_id"]
    job = await runtime.jobs.claim(job_type="workflow")
    assert job["payload"] == {"action": "start"}
    config = runtime.runner.config(project["thread_id"])
    with monkeypatch.context() as patch:
        patch.setattr(graph, "AgentState", LegacyState)
        legacy = graph.build_graph(runtime.services, runtime.graph.checkpointer)
        await legacy.ainvoke({**initial_state(project_id, TEST_BRIEF), "publication_ids": {}}, config)
        assert "publication_ids" in (await legacy.aget_state(config)).values

    assert await runtime.jobs.complete(job)
    await select_first_topic(client, runtime, project_id)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "draft_review"
    assert "publication_ids" not in (await runtime.graph.aget_state(config)).values


@pytest.mark.asyncio
async def test_retry_continues_after_consumed_decision():
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(
        values={"pending_action": None}, next=("write_draft",), tasks=(SimpleNamespace(interrupts=()),)
    )
    runner = WorkflowRunner(graph, AsyncMock())
    await runner.resume("project", "thread", {"review_task_id": "accepted"})
    graph.ainvoke.assert_awaited_once_with(None, config=runner.config("thread"))


@pytest.mark.asyncio
async def test_old_retry_preserves_new_interrupt():
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(
        values={"pending_action": {"id": "new"}}, next=("review_draft",),
        tasks=(SimpleNamespace(interrupts=("waiting",)),),
    )
    runner = WorkflowRunner(graph, AsyncMock())
    await runner.resume("project", "thread", {"review_task_id": "old"})
    graph.ainvoke.assert_not_awaited()


async def test_worker_lease_and_decision_replay(client, runtime, monkeypatch):
    import asyncio

    from app import worker
    from conftest import create_project, progress

    project_id = await create_project(client)
    runtime.jobs.lease_seconds = 0
    entered = asyncio.Event()
    proceed = asyncio.Event()
    original_start = runtime.runner.start

    async def delayed_start(*args):
        entered.set()
        await proceed.wait()
        return await original_start(*args)

    monkeypatch.setattr(runtime.runner, "start", delayed_start)
    proxy = SimpleNamespace(db=runtime.db, runner=runtime.runner, jobs=runtime.jobs, close=AsyncMock())
    monkeypatch.setattr(worker, "create_runtime", AsyncMock(return_value=proxy))
    task = asyncio.create_task(worker.run_worker(once=True))
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        assert await runtime.jobs.claim() is None
    finally:
        proceed.set()
        await task

    state = await progress(client, project_id)
    assert state["status"] == "awaiting_decision"
    assert state["workflow_status"] == "waiting"
    pending = state["pending_action"]
    path = f"/api/v1/projects/{project_id}/topics/{pending['id']}/decision"
    payload = {"action": "regenerate", "batch_id": pending["target_id"]}
    accepted = await client.post(path, json=payload)
    repeated = await client.post(path, json=payload)
    assert accepted.status_code == repeated.status_code == 202
    assert repeated.json()["duplicate"]
    assert repeated.json()["job_id"] == accepted.json()["job_id"]
