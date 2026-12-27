"""在 PostgreSQL 中验证自动发布确认、事务回滚和权限降级。"""

import asyncio

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.core.errors import DomainError
from app.core.ids import new_id
from conftest import create_project, drain_worker, reach_preview


@pytest.fixture
async def confirmed(client, runtime):
    project = await create_project(client)
    release = (await reach_preview(client, runtime, project))["latest_release"]
    accounts = (await client.get(f"/api/v1/projects/{project}/accounts")).json()["items"]
    decision = {
        "action": "auto", "operator_id": "test-operator", "channels": ["xhs", "wechat"],
        "account_ids": {row["channel"]: row["id"] for row in accounts},
        "previewed_product_ids": [release["xhs_product_id"], release["wechat_product_id"]],
    }
    plan, confirmation = await runtime.services.publishing.create_plan(project, release["id"], decision)
    return project, release["id"], plan, confirmation


async def assert_nothing_registered(runtime, project):
    assert await runtime.services.publishing.list_publications(project) == []
    assert not await runtime.db.fetch_all(
        "SELECT id FROM jobs WHERE project_id = %s AND job_type = 'publication'", (project,)
    )


@pytest.mark.parametrize("change", [
    {"account_ids": {"xhs": "other-account"}},
    {"channels": ["wechat"]},
    {"xhs_product_id": "other-product"},
    {"wechat_product_id": "other-product"},
])
async def test_register_checks_persisted_snapshot(runtime, confirmed, change):
    project, _, _, confirmation = confirmed
    await runtime.db.execute(
        "UPDATE publish_confirmations SET plan_snapshot = plan_snapshot || %s WHERE id = %s",
        (Jsonb(change), confirmation["id"]),
    )
    with pytest.raises(DomainError) as exc:
        await runtime.services.publishing.register(*confirmed)
    assert exc.value.code == "stale_publish_confirmation"
    await assert_nothing_registered(runtime, project)


@pytest.mark.parametrize("change", ["account", "channel", "plan_channels"])
async def test_execute_rejects_changed_target_before_submit(runtime, confirmed, change):
    project, _, plan, _ = confirmed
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
            "UPDATE publish_plans SET channels = %s WHERE id = %s", (Jsonb(["xhs"]), plan["id"])
        )

    result = await service.execute(publication["id"])
    assert result["status"] == "invalidated"
    assert result["error"]["code"] == "stale_confirmation"
    assert result["attempts"] == 0
    assert runtime.publisher.submissions == []


async def test_concurrent_execute_submits_once(runtime, confirmed, monkeypatch):
    service = runtime.services.publishing
    await service.register(*confirmed)
    publication = (await service.list_publications(confirmed[0]))[0]
    original_preview = service.preview
    ready = asyncio.Barrier(2)

    async def load_preview(release_id):
        preview = await original_preview(release_id)
        await ready.wait()
        return preview

    monkeypatch.setattr(service, "preview", load_preview)
    await asyncio.wait_for(asyncio.gather(
        service.execute(publication["id"]), service.execute(publication["id"]),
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
    result = await service.execute(publication["id"])
    assert result["status"] == "succeeded"
    assert result["receipt"]["verified"]
    assert runtime.publisher.submissions == []


async def test_second_job_failure_rolls_back_both_channels(runtime, confirmed, monkeypatch):
    # 第二个渠道插入相同的任务主键，触发真实数据库约束错误。
    def duplicate_job_id(prefix):
        return "job_duplicate" if prefix == "job" else new_id(prefix)

    monkeypatch.setattr("app.core.services.publishing.new_id", duplicate_job_id)
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        await runtime.services.publishing.register(*confirmed)
    assert exc.value.diag.table_name == "jobs"
    await assert_nothing_registered(runtime, confirmed[0])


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
