"""在 PostgreSQL 中验证自动发布确认、事务回滚和权限降级。"""

import asyncio

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.core.errors import DomainError
from app.core.ids import new_id
from app.core.services import automatic
from conftest import create_project, drain_worker, reach_preview


@pytest.fixture
async def publish_decision(client, runtime):
    project = await create_project(client)
    release = (await reach_preview(client, runtime, project))["latest_release"]
    accounts = (await client.get(f"/api/v1/projects/{project}/accounts")).json()["items"]
    decision = {
        "action": "auto", "operator_id": "test-operator", "channels": ["xhs", "wechat"],
        "account_ids": {row["channel"]: row["id"] for row in accounts},
        "previewed_product_ids": [release["xhs_product_id"], release["wechat_product_id"]],
    }
    return {"project_id": project, "release_id": release["id"]}, decision


@pytest.fixture
async def confirmed(runtime, publish_decision):
    state, decision = publish_decision
    project, release_id = state["project_id"], state["release_id"]
    plan, confirmation = await runtime.services.publishing.create_plan(project, release_id, decision)
    return project, release_id, plan, confirmation


async def assert_nothing_registered(runtime, project):
    assert await runtime.services.publishing.list_publications(project) == []
    assert not await runtime.db.fetch_all(
        "SELECT id FROM jobs WHERE project_id = %s AND job_type = 'publication'", (project,)
    )


async def test_replayed_decision_reuses_plan_and_confirmation(client, runtime):
    project = await create_project(client)
    release = (await reach_preview(client, runtime, project))["latest_release"]
    account = (await runtime.services.projects.list_accounts(project, "xhs"))[0]
    decision = {
        "decision_id": new_id("decision"), "action": "auto", "operator_id": "test-operator",
        "channels": ["xhs"], "account_ids": {"xhs": account["id"]},
        "previewed_product_ids": [release["xhs_product_id"], release["wechat_product_id"]],
    }
    service = runtime.services.publishing
    first = await service.create_plan(project, release["id"], decision)
    replayed = await service.create_plan(project, release["id"], decision)
    assert replayed == first
    plan, confirmation = first
    assert "plan_id" not in plan
    assert "confirmation_id" not in confirmation
    assert confirmation["plan_id"] == plan["id"]
    assert "plan_snapshot" not in confirmation
    saved = await runtime.db.fetch_one(
        "SELECT plan_snapshot FROM publish_confirmations WHERE id = %s", (confirmation["id"],)
    )
    assert saved["plan_snapshot"] is None
    state = {"project_id": project, "release_id": release["id"]}
    updates = await service.confirm_and_register(state, decision)
    assert updates["publish_plan"] == {"id": plan["id"]}
    assert updates["publish_confirmation"] == {"id": confirmation["id"]}
    assert await service.confirm_and_register(state, decision) == updates
    stage = await runtime.db.fetch_one(
        "SELECT records FROM workflow_stages WHERE project_id = %s AND stage = 'publications'", (project,)
    )
    assert stage["records"] == {}
    for table in ("publish_plans", "publish_confirmations", "publications"):
        rows = await runtime.db.fetch_all(f"SELECT id FROM {table} WHERE project_id = %s", (project,))
        assert len(rows) == 1
    jobs = await runtime.db.fetch_all(
        "SELECT id FROM jobs WHERE project_id = %s AND job_type = 'publication'", (project,),
    )
    assert len(jobs) == 1


@pytest.mark.parametrize("table, field, value", [
    ("publish_plans", "account_ids", Jsonb({"xhs": "other-account"})),
    ("publish_plans", "channels", Jsonb(["wechat"])),
    ("releases", "xhs_product_id", "other-product"),
    ("releases", "wechat_product_id", "other-product"),
])
async def test_publish_targets_cannot_change_in_place(runtime, confirmed, table, field, value):
    _, release_id, plan, _ = confirmed
    row_id = plan["id"] if table == "publish_plans" else release_id
    with pytest.raises(psycopg.errors.CheckViolation):
        await runtime.db.execute(f"UPDATE {table} SET {field} = %s WHERE id = %s", (value, row_id))


@pytest.mark.parametrize("invalidated", ["plan", "confirmation"])
async def test_register_rejects_invalid_plan_or_confirmation(runtime, confirmed, invalidated):
    project, _, plan, confirmation = confirmed
    if invalidated == "plan":
        await runtime.db.execute("UPDATE publish_plans SET status = 'invalidated' WHERE id = %s", (plan["id"],))
        expected = "invalid_publish_plan"
    else:
        await runtime.db.execute("UPDATE publish_confirmations SET valid = false WHERE id = %s", (confirmation["id"],))
        expected = "stale_publish_confirmation"
    with pytest.raises(DomainError) as exc:
        await runtime.services.publishing.register(*confirmed)
    assert exc.value.code == expected
    await assert_nothing_registered(runtime, project)


@pytest.mark.parametrize("change", ["account", "channel", "confirmation"])
async def test_execute_rejects_changed_target_before_submit(runtime, confirmed, change):
    project, _, _, confirmation = confirmed
    service = runtime.services.publishing
    await service.register(*confirmed)
    publication = next(row for row in await service.list_publications(project) if row["channel"] == "xhs")
    if change == "account":
        # 同品牌、同渠道、已授权的另一账号也必须重新确认。
        other_id = new_id("account")
        await runtime.db.execute(
            "INSERT INTO channel_accounts(id, brand_id, channel, name, authorized, provider) "
            "SELECT %s, brand_id, channel, '另一个账号', true, provider FROM channel_accounts WHERE id = %s",
            (other_id, publication["target_account_id"]),
        )
        await runtime.db.execute(
            "UPDATE publications SET target_account_id = %s WHERE id = %s", (other_id, publication["id"])
        )
    elif change == "channel":
        await runtime.db.execute("UPDATE publications SET channel = 'wechat' WHERE id = %s", (publication["id"],))
    else:
        await runtime.db.execute(
            "UPDATE publish_confirmations SET valid = false WHERE id = %s", (confirmation["id"],)
        )

    result = await automatic.execute(service, publication["id"])
    assert result["status"] == "invalidated"
    assert result["error"]["code"] == ("validation_failed" if change == "confirmation" else "stale_confirmation")
    assert result["attempts"] == 0
    assert runtime.publisher.submissions == []


async def test_retry_rejects_revoked_confirmation(runtime, confirmed):
    project, _, _, confirmation = confirmed
    service = runtime.services.publishing
    await service.register(*confirmed)
    publication = (await service.list_publications(project))[0]
    await runtime.db.execute("UPDATE publications SET status = 'failed' WHERE id = %s", (publication["id"],))
    await runtime.db.execute("UPDATE publish_confirmations SET valid = false WHERE id = %s", (confirmation["id"],))
    with pytest.raises(DomainError) as exc:
        await automatic.retry_publication(service, publication["id"])
    assert exc.value.code == "invalid_publish_plan"
    assert (await service.get_publication(publication["id"]))["status"] == "failed"


async def test_concurrent_execute_submits_once(runtime, confirmed, monkeypatch):
    service = runtime.services.publishing
    await service.register(*confirmed)
    publication = (await service.list_publications(confirmed[0]))[0]
    original_preview = service.channel_preview
    ready = asyncio.Barrier(2)

    async def load_preview(release, channel):
        preview = await original_preview(release, channel)
        await ready.wait()
        return preview

    monkeypatch.setattr(service, "channel_preview", load_preview)
    await asyncio.wait_for(asyncio.gather(
        automatic.execute(service, publication["id"]), automatic.execute(service, publication["id"]),
    ), timeout=10)
    result = await service.get_publication(publication["id"])
    assert result["status"] == "succeeded"
    assert result["attempts"] == 1
    assert runtime.publisher.submissions == [publication["id"]]


@pytest.mark.parametrize(("status", "task_id"), [("processing", "platform-task"), ("result_unknown", None)])
async def test_execute_only_checks_receipt_after_possible_submission(runtime, confirmed, status, task_id):
    service = runtime.services.publishing
    await service.register(*confirmed)
    publication = (await service.list_publications(confirmed[0]))[0]
    await runtime.db.execute(
        "UPDATE publications SET status = %s, platform_task_id = %s WHERE id = %s",
        (status, task_id, publication["id"]),
    )
    result = await automatic.execute(service, publication["id"])
    assert result["status"] == "succeeded"
    assert result["receipt"]["verified"]
    assert runtime.publisher.submissions == []


async def test_receipt_started_before_acceptance_preserves_platform_task(runtime, confirmed, monkeypatch):
    service = runtime.services.publishing
    await service.register(*confirmed)
    publication = (await service.list_publications(confirmed[0]))[0]
    publication_id = publication["id"]
    submitted = asyncio.Event()
    finish_submission = asyncio.Event()
    checking_without_id = asyncio.Event()
    finish_old_check = asyncio.Event()

    async def submit(channel, publication, content):
        submitted.set()
        await finish_submission.wait()
        return {"platform_task_id": "accepted-by-platform", "receipt": {"accepted": True}}

    async def receipt(channel, publication):
        if publication["platform_task_id"]:
            return {"status": "processing", "receipt": {"accepted": True}}
        checking_without_id.set()
        await finish_old_check.wait()
        return {"status": "result_unknown", "receipt": {"message": "no task id"}}

    monkeypatch.setattr(runtime.publisher, "submit", submit)
    monkeypatch.setattr(runtime.publisher, "receipt", receipt)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        execution = group.create_task(automatic.execute(service, publication_id))
        await submitted.wait()
        old_check = group.create_task(automatic.refresh_receipt(service, publication_id))
        await checking_without_id.wait()
        finish_submission.set()
        assert (await execution)["platform_task_id"] == "accepted-by-platform"
        finish_old_check.set()

    result = old_check.result()
    assert result["status"] == "processing"
    assert result["platform_task_id"] == "accepted-by-platform"
    assert result["receipt"] == {"accepted": True}


async def test_second_job_failure_rolls_back_both_channels(runtime, publish_decision, monkeypatch):
    # 第二个渠道插入相同的任务主键，触发真实数据库约束错误。
    def duplicate_job_id(prefix):
        return "job_duplicate" if prefix == "job" else new_id(prefix)

    monkeypatch.setattr("app.infrastructure.jobs.queue.new_id", duplicate_job_id)
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        await runtime.services.publishing.confirm_and_register(*publish_decision)
    assert exc.value.diag.table_name == "jobs"
    project = publish_decision[0]["project_id"]
    await assert_nothing_registered(runtime, project)
    for table in ("publish_plans", "publish_confirmations"):
        assert not await runtime.db.fetch_all(f"SELECT id FROM {table} WHERE project_id = %s", (project,))
    assert not await runtime.db.fetch_one(
        "SELECT 1 FROM workflow_stages WHERE project_id = %s AND stage = 'publications'", (project,)
    )


async def test_new_product_invalidates_previous_release(runtime, confirmed):
    project, release_id, plan, confirmation = confirmed
    service = runtime.services.publishing
    await service.register(*confirmed)
    preview = await service.preview(release_id)
    product = new_id("wechatdoc")
    await runtime.db.execute(
        "INSERT INTO channel_products(id, project_id, source_version_id, channel, version_no, status, content) "
        "SELECT %s, project_id, source_version_id, channel, version_no + 1, status, content "
        "FROM channel_products WHERE id = %s", (product, preview["wechat_product_id"]),
    )
    release, task = await service.prepare_release(
        project, preview["source_version_id"], preview["xhs"], await runtime.services.wechat.result(product)
    )
    assert release["id"] != release_id and task["target_id"] == release["id"]
    old = await runtime.db.fetch_one(
        "SELECT p.status, c.valid FROM publish_plans p JOIN publish_confirmations c ON c.plan_id = p.id "
        "WHERE p.id = %s AND c.id = %s", (plan["id"], confirmation["id"]),
    )
    assert old == {"status": "invalidated", "valid": False}
    await drain_worker(runtime)
    records = await service.list_publications(project)
    assert len(records) == 2 and all(row["status"] == "invalidated" for row in records)
    assert runtime.publisher.submissions == []


async def test_permission_failures_allow_manual_export(client, runtime, confirmed, monkeypatch):
    project, _, plan, _ = confirmed
    service = runtime.services.publishing
    await service.register(*confirmed)
    await runtime.db.execute(
        "UPDATE channel_accounts SET authorized = false WHERE id = %s", (plan["account_ids"]["wechat"],)
    )

    async def denied(channel, publication, content):
        raise DomainError("platform_permission_denied", "无发布权限")

    monkeypatch.setattr(runtime.publisher, "submit", denied)
    await drain_worker(runtime)
    records = await service.list_publications(project)
    assert {row["channel"]: row["error"]["code"] for row in records} == {
        "xhs": "platform_permission_denied", "wechat": "platform_authorization_missing",
    }
    for row in records:
        assert row["status"] == "failed" and not row["platform_task_id"]
        path = f"/api/v1/publications/{row['id']}"
        exported = await client.post(f"{path}/export")
        assert exported.status_code == 201, exported.text
        current = await service.get_publication(row["id"])
        assert current["mode"] == "manual" and current["status"] == "awaiting_backfill"
        assert current["export_asset_id"]
        assert (await client.post(f"{path}/retry")).status_code == 409
