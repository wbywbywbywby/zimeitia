"""模拟和 PostgreSQL 共用发布后续操作的 HTTP 验收，只使用进程内测试发布器。"""

import httpx

import conftest
from app import mock
from app.config import Settings
from app.main import app
from app.infrastructure.publishers.base import TestPublisher


async def publish(client, runtime, mode):
    project_id = await conftest.create_project(client)
    state = await conftest.reach_preview(client, runtime, project_id)
    base = f"/api/v1/projects/{project_id}"
    release = state["latest_release"]
    body = {
        "action": mode, "release_id": release["id"], "channels": ["xhs", "wechat"],
        "previewed": True, "previewed_product_ids": [release["xhs_product_id"], release["wechat_product_id"]],
    }
    if mode == "auto":
        accounts = (await client.get(f"{base}/accounts")).json()["items"]
        body.update(confirm=True, account_ids={item["channel"]: item["id"] for item in accounts})
    response = await client.post(f"{base}/releases/{state['pending_action']['id']}/decision", json=body)
    assert response.status_code == 202, response.text
    await conftest.drain_worker(runtime)
    records = (await client.get(f"{base}/publications")).json()["items"]
    return state, {item["channel"]: item for item in records}


async def check_manual(client, runtime):
    _, records = await publish(client, runtime, "manual")
    path = f"/api/v1/publications/{records['xhs']['id']}"
    assert (await client.post(f"{path}/export")).json()["status"] == "awaiting_backfill"
    for suffix in ("original", "corrected"):
        url = f"https://www.xiaohongshu.com/explore/test-{suffix}"
        response = await client.post(f"{path}/backfill", json={"url": url})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "succeeded"
        assert response.json()["manual_url"] == url
    bad = await client.post(f"{path}/backfill", json={"url": "https://mp.weixin.qq.com/s/example"})
    assert bad.status_code == 422
    assert (await client.get(path)).json()["manual_url"] == url
    assert (await client.post(f"{path}/retry")).status_code == 409


async def check_auto(client, runtime, monkeypatch):
    publisher = runtime.publisher
    assert isinstance(publisher, TestPublisher)
    publisher.fail_channels.add("xhs")
    original_receipt = publisher.receipt

    async def processing(channel, publication):
        if channel == "wechat":
            return {"status": "processing", "platform_task_id": f"test_{publication['id']}", "receipt": {}}
        return await original_receipt(channel, publication)

    monkeypatch.setattr(publisher, "receipt", processing)
    state, records = await publish(client, runtime, "auto")
    xhs, wechat = records["xhs"], records["wechat"]
    xhs_path = f"/api/v1/publications/{xhs['id']}"
    wechat_path = f"/api/v1/publications/{wechat['id']}"
    assert xhs["status"] == "failed" and not xhs["platform_task_id"]
    assert wechat["status"] == "processing" and wechat["platform_task_id"]
    assert (await client.post(f"{wechat_path}/retry")).status_code == 409
    monkeypatch.setattr(publisher, "receipt", original_receipt)
    publisher.unknown_channels.add("wechat")
    unknown = await client.post(f"{wechat_path}/receipt")
    assert unknown.json()["status"] == "result_unknown"
    assert (await client.post(f"{wechat_path}/retry")).status_code == 409

    async def rejected(channel, publication):
        return {"status": "failed", "platform_task_id": publication["platform_task_id"], "receipt": {}}

    monkeypatch.setattr(publisher, "receipt", rejected)
    failed = (await client.post(f"{wechat_path}/receipt")).json()
    assert failed["status"] == "failed" and failed["platform_task_id"] == wechat["platform_task_id"]
    assert (await client.post(f"{wechat_path}/retry")).status_code == 409
    assert publisher.submissions.count(wechat["id"]) == 1

    monkeypatch.setattr(publisher, "receipt", original_receipt)
    publisher.fail_channels.clear()
    retry = await client.post(f"{xhs_path}/retry")
    assert retry.status_code == 202 and retry.json()["status"] == "queued"
    await conftest.drain_worker(runtime)
    succeeded = (await client.get(xhs_path)).json()
    assert succeeded["status"] == "succeeded" and succeeded["receipt"]["verified"]
    assert publisher.submissions.count(xhs["id"]) == 2

    release_id = state["latest_release"]["id"]
    response = await client.post(
        f"/api/v1/projects/{state['id']}/releases/{release_id}/replan", json={"reason": "重新确认目标账号"}
    )
    assert response.status_code == 202, response.text
    await conftest.drain_worker(runtime)
    reopened = await conftest.progress(client, state["id"])
    assert reopened["pending_action"]["type"] == "release_preview"
    assert reopened["pending_action"]["id"] != state["pending_action"]["id"]
    assert (await client.get(xhs_path)).json() == succeeded
    assert (await client.get(wechat_path)).json() == failed
    if isinstance(runtime, mock.MockRuntime):
        confirmations = list(runtime.confirmations.values())
    else:
        confirmations = await runtime.db.fetch_all(
            "SELECT valid FROM publish_confirmations WHERE project_id = %s", (state["id"],)
        )
    assert len(confirmations) == 1 and confirmations[0]["valid"] is False


async def test_mock_publication_followup(monkeypatch):
    settings = Settings(_env_file=None, LLM_PROVIDER="local", IMAGE_PROVIDER="local", OPERATOR_KEYS={}, API_KEY=None)
    monkeypatch.setattr(mock, "get_settings", lambda: settings)
    runtime = mock.MockRuntime()
    monkeypatch.setattr(app.state, "runtime", runtime, raising=False)
    monkeypatch.setattr(conftest, "drain_worker", lambda runtime: runtime.queue.join())
    try:
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await check_manual(client, runtime)
            await check_auto(client, runtime, monkeypatch)
    finally:
        await runtime.close()


async def test_postgres_publication_followup(client, runtime, monkeypatch):
    await check_manual(client, runtime)
    await check_auto(client, runtime, monkeypatch)
