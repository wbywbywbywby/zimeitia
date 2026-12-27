from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from psycopg import OperationalError

from app.core.errors import DomainError
from app.core.nodes import outputs, publishing, review, topics
from app.core.runner import WorkflowRunner
from app.core.state import AgentState, initial_state
from app.core.usage import stream_preview


async def test_preview_connection_error_does_not_interrupt_workflow():
    async def generate(state, config):
        await stream_preview.get()("正在写稿")
        return {"title": "已生成"}

    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(values={}, tasks=())
    graph.ainvoke.side_effect = generate
    db = AsyncMock()
    db.execute.side_effect = OperationalError("预览连接暂时中断")
    result = await WorkflowRunner(graph, db).start("project", "thread", {})
    assert result == {"title": "已生成"}
    assert stream_preview.get() is None


async def test_resume_checkpoint_with_legacy_publication_ids(client, runtime):
    from langgraph.graph import START, StateGraph
    from conftest import progress, select_first_topic, TEST_BRIEF

    class LegacyState(AgentState, total=False):
        publication_ids: dict[str, str]

    project = await runtime.services.projects.create(TEST_BRIEF, "旧版项目")
    project_id = project["project_id"]
    job = await runtime.jobs.claim(job_type="workflow")
    assert job["payload"] == {"action": "start"}
    config = runtime.runner.config(project["thread_id"])
    builder = StateGraph(LegacyState)
    builder.add_node("propose_topics", partial(topics.propose_topics, services=runtime.services))
    builder.add_node("choose_topic", partial(topics.choose_topic, services=runtime.services))
    builder.add_edge(START, "propose_topics")
    builder.add_edge("propose_topics", "choose_topic")
    legacy = builder.compile(checkpointer=runtime.graph.checkpointer)
    await legacy.ainvoke({**initial_state(project_id, TEST_BRIEF), "publication_ids": {}}, config)
    assert (await legacy.aget_state(config)).next == ("choose_topic",)

    assert await runtime.jobs.complete(job)
    await select_first_topic(client, runtime, project_id)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "draft_review"
    assert "publication_ids" not in (await runtime.graph.aget_state(config)).values


async def test_choose_topic_uses_accepted_decision_without_database(monkeypatch):
    services = SimpleNamespace(topics=AsyncMock())
    state = {"pending_action": {"id": "task"}, "topic_batch": {"id": "batch", "topics": [{"id": "chosen"}]}}
    decision = {"review_task_id": "task", "action": "select", "topic_id": "chosen"}
    monkeypatch.setattr(topics, "interrupt", lambda _: decision)

    result = await topics.choose_topic(state, services)
    assert result == {"selected_topic_id": "chosen", "pending_action": None}
    services.topics.get_topic.assert_not_awaited()


@pytest.mark.parametrize("module, node", [
    (topics, topics.choose_topic),
    (review, review.review_draft),
    (outputs, outputs.await_retry),
    (publishing, publishing.review_release),
])
async def test_waiting_node_rejects_mismatched_review_task(monkeypatch, module, node):
    state = {
        "project_id": "project", "pending_action": {"id": "current"}, "topic_batch": {},
        "draft_version_id": "draft", "check_result": {}, "release_id": "release",
    }
    monkeypatch.setattr(module, "interrupt", lambda _: {"review_task_id": "old"})
    with pytest.raises(DomainError) as exc:
        await node(state, SimpleNamespace(publishing=AsyncMock()))
    assert exc.value.code == "stale_review_task"


@pytest.mark.parametrize("mode", ["manual", "auto"])
async def test_review_release_saves_only_ids(monkeypatch, mode):
    services = SimpleNamespace(publishing=AsyncMock())
    services.publishing.confirm_and_register.return_value = {
        "publish_plan": {"id": "plan"},
        "publish_confirmation": {"id": "confirmation"} if mode == "auto" else None,
        "pending_action": None,
    }
    state = {"project_id": "project", "release_id": "release", "pending_action": {"id": "task"}}
    monkeypatch.setattr(publishing, "interrupt", lambda _: {"review_task_id": "task", "action": mode, "release_id": "release"})

    result = await publishing.review_release(state, services)
    services.publishing.confirm_and_register.assert_awaited_once_with(
        state, {"review_task_id": "task", "action": mode, "release_id": "release"}
    )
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
    # 用旧版的两节点结构写入确认后、登记前的真实检查点。
    from langgraph.graph import START, StateGraph

    builder = StateGraph(AgentState)
    builder.add_node("review_release", lambda state: {})
    builder.add_node("register_publications", lambda state: {})
    builder.add_edge(START, "review_release")
    builder.add_edge("review_release", "register_publications")
    legacy = builder.compile(checkpointer=runtime.graph.checkpointer)
    await legacy.aupdate_state(config, {
        "release_id": release["id"],
        "publish_plan": plan, "publish_confirmation": confirmation, "pending_action": None,
    }, as_node="review_release")
    assert (await legacy.aget_state(config)).next == ("register_publications",)

    await runtime.runner.resume(project_id, thread_id, decision)
    records = await runtime.services.publishing.list_publications(project_id)
    assert [row["plan_id"] for row in records] == [plan["id"]]
    assert (await runtime.graph.aget_state(config)).next == ()


@pytest.mark.asyncio
async def test_retry_continues_after_consumed_decision():
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(
        values={"pending_action": None}, next=("write_draft",), tasks=(SimpleNamespace(interrupts=()),)
    )
    graph.ainvoke.return_value = {"pending_action": None}
    runner = WorkflowRunner(graph, AsyncMock())
    await runner.resume("project", "thread", {"review_task_id": "accepted"})
    graph.ainvoke.assert_awaited_once_with(None, config=runner.config("thread"))


@pytest.mark.asyncio
async def test_old_retry_preserves_new_interrupt():
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(
        values={"pending_action": {"id": "new"}}, next=("review_draft",),
        tasks=(SimpleNamespace(interrupts=("waiting",), state=None),),
    )
    runner = WorkflowRunner(graph, AsyncMock())
    await runner.resume("project", "thread", {"review_task_id": "old"})
    graph.ainvoke.assert_not_awaited()


@pytest.mark.parametrize("pending_id", ["accepted", "next"])
async def test_resume_reaches_interrupt_before_applying_matching_decision(pending_id):
    graph = AsyncMock()
    graph.aget_state.return_value = SimpleNamespace(
        values={"pending_action": {"id": pending_id}}, next=("review_draft",),
        tasks=(SimpleNamespace(interrupts=()),),
    )
    waiting = {"pending_action": {"id": pending_id}, "__interrupt__": ("waiting",)}
    resumed = {"pending_action": None}
    graph.ainvoke.side_effect = [waiting, resumed]
    runner = WorkflowRunner(graph, AsyncMock())
    decision = {"review_task_id": "accepted"}

    result = await runner.resume("project", "thread", decision)

    if pending_id == "accepted":
        assert result == resumed
        assert graph.ainvoke.await_count == 2
        assert graph.ainvoke.await_args.args[0].resume == decision
    else:
        assert result == waiting
        graph.ainvoke.assert_awaited_once_with(None, config=runner.config("thread"))


async def test_decision_resumes_checkpoint_saved_before_interrupt(client, runtime):
    from conftest import create_project, drain_worker, progress, select_first_topic

    project_id = await create_project(client)
    await drain_worker(runtime)
    project = await runtime.services.projects.get(project_id)
    config = runtime.runner.config(project["thread_id"])
    interrupted = await runtime.runner.get_state(config)
    assert any(task.interrupts for task in interrupted.tasks)
    before_interrupt = await runtime.graph.aupdate_state(
        interrupted.config, {"pending_action": interrupted.values["pending_action"]}, as_node="propose_topics",
    )
    checkpoint = await runtime.graph.aget_state(before_interrupt)
    assert checkpoint.next == ("choose_topic",)
    assert not any(task.interrupts for task in checkpoint.tasks)

    await select_first_topic(client, runtime, project_id)

    assert (await progress(client, project_id))["pending_action"]["type"] == "draft_review"


@pytest.mark.parametrize("paused", [False, True])
async def test_restarted_preview_recovers_prepared_checkpoint(paused):
    graph = AsyncMock()
    graph.ainvoke.return_value = {}
    ready = {"status": "ready", "source_version_id": "approved"}
    values = {
        "release_id": "release", "publish_plan": {"status": "reopen_preview"},
        "approved_version_id": "approved", "xhs_result": ready, "wechat_result": ready,
    }
    graph.aget_state.return_value = SimpleNamespace(
        values=values, next=("review_release" if paused else "prepare_preview",),
        tasks=(SimpleNamespace(interrupts=("waiting",) if paused else (), state=None),),
    )
    runner = WorkflowRunner(graph, AsyncMock())

    result = await runner.restart_preview("project", "thread", "release")

    if paused:
        assert result == values
        graph.ainvoke.assert_not_awaited()
    else:
        graph.ainvoke.assert_awaited_once_with(None, config=runner.config("thread"))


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
        project_id, task["id"], payload, old_operator, runtime.services.topics.validate_decision,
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


@pytest.mark.parametrize("max_attempts", [1, 2])
async def test_workflow_errors_are_final_only_after_retries(client, runtime, monkeypatch, max_attempts):
    from app.worker import execute_claimed_job
    from conftest import create_project, progress

    project_id = await create_project(client)
    await runtime.db.execute("UPDATE jobs SET max_attempts = %s WHERE project_id = %s", (max_attempts, project_id))
    job = await runtime.jobs.claim()
    with monkeypatch.context() as patch:
        patch.setattr(runtime.graph, "ainvoke", AsyncMock(side_effect=RuntimeError("模拟工作流异常")))
        with pytest.raises(RuntimeError, match="模拟工作流异常"):
            await execute_claimed_job(runtime, job)

    failed_attempt = await runtime.services.projects.get_job(job["id"])
    state = await progress(client, project_id)
    assert failed_attempt["last_error"] == "模拟工作流异常"
    assert failed_attempt["locked_at"] is None
    if max_attempts == 1:
        assert failed_attempt["status"] == "failed"
        assert state["status"] == state["workflow_status"] == "failed"
        assert state["current_stage"] == "workflow_failed"
        assert state["last_error"] == "模拟工作流异常"
        assert await runtime.jobs.claim() is None
        return

    assert failed_attempt["status"] == "queued"
    assert state["status"] == state["workflow_status"] == "queued"
    assert state["last_error"] is None
    assert await runtime.jobs.claim() is None
    await runtime.db.execute("UPDATE jobs SET run_at = now() WHERE id = %s", (job["id"],))
    await runtime.db.execute("UPDATE workflow_runs SET last_error = '旧执行错误' WHERE project_id = %s", (project_id,))
    retry = await runtime.jobs.claim()
    assert retry["attempts"] == 2
    assert await execute_claimed_job(runtime, retry)
    finished = await runtime.services.projects.get_job(job["id"])
    assert finished["status"] == "succeeded"
    assert finished["locked_at"] is None and finished["last_error"] is None
    state = await progress(client, project_id)
    assert state["status"] == "awaiting_decision"
    assert state["workflow_status"] == "waiting"
    assert state["last_error"] is None


@pytest.mark.parametrize("max_attempts", [1, 2])
async def test_older_workflow_failure_preserves_next_decision(client, runtime, monkeypatch, max_attempts):
    from app.worker import execute_claimed_job
    from conftest import create_project, progress

    project_id = await create_project(client)
    await runtime.db.execute("UPDATE jobs SET max_attempts = %s WHERE project_id = %s", (max_attempts, project_id))
    start_job = await runtime.jobs.claim()
    invoke = runtime.graph.ainvoke

    async def pause_then_fail(*args, **kwargs):
        await invoke(*args, **kwargs)
        result = (await runtime.runner.get_state(kwargs["config"])).values
        pending = result["pending_action"]
        batch = result["topic_batch"]
        accepted = await client.post(
            f"/api/v1/projects/{project_id}/topics/{pending['id']}/decision",
            json={"action": "select", "batch_id": batch["id"], "topic_id": batch["topics"][0]["id"]},
        )
        assert accepted.status_code == 202, accepted.text
        raise RuntimeError("模拟等待点已保存后任务中断")

    with monkeypatch.context() as patch:
        patch.setattr(runtime.graph, "ainvoke", pause_then_fail)
        with pytest.raises(RuntimeError, match="模拟等待点已保存后任务中断"):
            await execute_claimed_job(runtime, start_job)

    state = await progress(client, project_id)
    assert state["status"] == state["workflow_status"] == "queued"
    assert state["last_error"] is None
    if max_attempts == 2:
        assert await runtime.jobs.claim() is None
        await runtime.db.execute("UPDATE jobs SET run_at = now() WHERE id = %s", (start_job["id"],))
        retry = await runtime.jobs.claim()
        assert retry["id"] == start_job["id"] and retry["attempts"] == 2
        assert await execute_claimed_job(runtime, retry)

    decision_job = await runtime.jobs.claim()
    assert decision_job["payload"]["action"] == "resume"
    assert await execute_claimed_job(runtime, decision_job)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "draft_review"
