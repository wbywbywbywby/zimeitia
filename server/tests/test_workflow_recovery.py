from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import DomainError
from app.core.nodes import publishing, topics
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


async def test_choose_topic_checks_checkpoint_without_database(monkeypatch):
    services = SimpleNamespace(topics=AsyncMock())
    state = {"pending_action": {"id": "task"}, "topic_batch": {"id": "batch", "topics": [{"id": "chosen"}]}}
    decision = {"review_task_id": "task", "action": "select", "topic_id": "chosen"}
    monkeypatch.setattr(topics, "interrupt", lambda _: decision)

    result = await topics.choose_topic(state, services)
    assert result == {"selected_topic_id": "chosen", "pending_action": None}
    decision["topic_id"] = "other"
    with pytest.raises(DomainError) as exc:
        await topics.choose_topic(state, services)
    assert exc.value.code == "topic_not_in_batch"
    services.topics.get_topic.assert_not_awaited()


@pytest.mark.parametrize("mode", ["manual", "auto"])
async def test_review_release_saves_only_ids(monkeypatch, mode):
    plan = {"id": "plan", "status": "confirmed", "channels": ["xhs"]}
    confirmation = {"id": "confirmation", "plan_snapshot": plan} if mode == "auto" else None
    services = SimpleNamespace(publishing=AsyncMock())
    services.publishing.create_plan.return_value = (plan, confirmation)
    state = {"project_id": "project", "release_id": "release", "pending_action": {"id": "task"}}
    monkeypatch.setattr(publishing, "interrupt", lambda _: {"action": mode, "release_id": "release"})

    result = await publishing.review_release(state, services)
    assert result["publish_plan"] == {"id": "plan"}
    assert result["publish_confirmation"] == ({"id": "confirmation"} if mode == "auto" else None)
    assert result["pending_action"] is None


async def test_resume_checkpoint_with_full_publish_objects(client, runtime):
    from conftest import create_project, reach_preview

    project_id = await create_project(client)
    state = await reach_preview(client, runtime, project_id)
    release = state["latest_release"]
    accounts = await runtime.services.projects.list_accounts(project_id, "xhs")
    decision = {
        "action": "auto", "operator_id": "test-operator", "channels": ["xhs"],
        "account_ids": {"xhs": accounts[0]["id"]},
        "previewed_product_ids": [release["xhs_product_id"], release["wechat_product_id"]],
    }
    plan, confirmation = await runtime.services.publishing.create_plan(project_id, release["id"], decision)
    thread_id = (await runtime.services.projects.get(project_id))["thread_id"]
    config = runtime.runner.config(thread_id)
    # 模拟旧版在确认发布后、登记前写入的 PostgreSQL 检查点。
    await runtime.graph.aupdate_state(config, {
        "publish_plan": plan, "publish_confirmation": confirmation, "pending_action": None,
    }, as_node="review_release")
    assert (await runtime.graph.aget_state(config)).next == ("register_publications",)

    await runtime.runner.resume(project_id, thread_id, decision)
    records = await runtime.services.publishing.list_publications(project_id)
    assert [row["plan_id"] for row in records] == [plan["id"]]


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

@pytest.mark.parametrize("old_operator", ["local-development", "service-account", "legacy-editor"])
async def test_legacy_decision_replay_preserves_audit_and_job(client, runtime, old_operator):
    """升级后重试旧决定，复用原任务并保留原操作人。"""
    from conftest import create_project, drain_worker, progress

    project_id = await create_project(client)
    await drain_worker(runtime)
    task = (await progress(client, project_id))["pending_action"]
    batch = (await runtime.services.topics.list_batches(project_id))[0]
    payload = {"action": "select", "batch_id": batch["id"], "topic_id": batch["topics"][0]["id"]}
    original = await runtime.services.reviews.submit(
        project_id, task["id"], "select", payload, old_operator,
        runtime.services.topics.validator("select", payload),
    )
    assert await drain_worker(runtime) == 1
    history = await runtime.services.reviews.history(project_id)
    assert history[0]["operator_id"] == old_operator
    job = await runtime.services.projects.get_job(original["job_id"])
    assert job["status"] == "succeeded"

    path = f"/api/v1/projects/{project_id}/topics/{task['id']}/decision"
    repeated = await client.post(path, json=payload)
    assert repeated.status_code == 202, repeated.text
    assert repeated.json() == {**original, "status": "already_accepted", "duplicate": True}

    changed = await client.post(path, json={**payload, "topic_id": batch["topics"][1]["id"]})
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "stale_review_task"
    assert await drain_worker(runtime) == 0
    assert await runtime.services.reviews.history(project_id) == history
    assert await runtime.services.projects.get_job(original["job_id"]) == job
