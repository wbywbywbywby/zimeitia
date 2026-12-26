"""两种运行模式通过同一组 HTTP 断言检查项目与品牌列表。"""

from datetime import datetime

import httpx

from app import mock
from app.config import Settings
from app.main import app
from conftest import drain_worker, progress


PROJECTS = "/api/v1/projects"
BRANDS = "/api/v1/brands"


async def check_lists(client, runtime, drain):
    brief = {**mock.DEMO_BRIEF, "requirements": "写一份带猫出门的准备清单"}
    runtime.settings.operator_keys = Settings(_env_file=None, OPERATOR_KEYS={
        "admin": {"key": "test-admin", "role": "admin"},
        "editor": {"key": "test-editor", "brand_ids": []},
    }).operator_keys
    for path in (PROJECTS, BRANDS):
        assert (await client.get(path)).status_code == 401
    client.headers.update({"X-Operator-Id": "admin", "X-API-Key": "test-admin"})

    async def create(**brand):
        response = await client.post(PROJECTS, json={"brief": brief, **brand})
        assert response.status_code == 202, response.text
        return response.json()

    async def items(path, **params):
        response = await client.get(path, params=params)
        assert response.status_code == 200, response.text
        return response.json()["items"]

    first = await create(brand_name="甲品牌")
    other = await create(brand_name="乙品牌")
    await drain()
    first_id = first["project_id"]
    brand_id = first["brand_id"]
    state = await progress(client, first_id)
    task = state["pending_action"]
    batch = (await items(f"{PROJECTS}/{first_id}/topics"))[0]
    response = await client.post(
        f"{PROJECTS}/{first_id}/topics/{task['id']}/decision",
        json={"action": "select", "batch_id": batch["id"], "topic_id": batch["topics"][0]["id"]},
    )
    assert response.status_code == 202, response.text
    await drain()
    state = await progress(client, first_id)
    rows = await items(PROJECTS)
    assert [row["id"] for row in rows] == [first_id, other["project_id"]]
    assert datetime.fromisoformat(rows[0]["updated_at"]) > datetime.fromisoformat(rows[1]["updated_at"])
    assert datetime.fromisoformat(rows[0]["created_at"]) < datetime.fromisoformat(rows[1]["created_at"])
    assert rows[0]["brand_id"] == brand_id
    assert rows[0]["brand_name"] == "甲品牌"
    assert rows[0]["title"] == state["latest_manuscript"]["title"] != brief["requirements"]
    assert rows[1]["title"] == brief["requirements"]
    assert rows[0]["status"] == state["status"]
    assert rows[0]["current_stage"] == rows[0]["pending_action"] == "draft_review"
    assert rows[1]["pending_action"] == "topic_selection"
    assert await items(PROJECTS, limit=1) == rows[:1]
    assert (await client.get(PROJECTS, params={"limit": 0})).status_code == 422
    assert (await client.get(PROJECTS, params={"limit": 101})).status_code == 422
    assert await items(PROJECTS, status=state["status"]) == rows
    assert await items(PROJECTS, status="published") == []
    assert await items(PROJECTS, brand_id=other["brand_id"]) == rows[1:]
    brands = await items(BRANDS)
    assert {item["id"]: item["name"] for item in brands} == {brand_id: "甲品牌", other["brand_id"]: "乙品牌"}

    client.headers.update({"X-Operator-Id": "editor", "X-API-Key": "test-editor"})
    assert await items(PROJECTS) == []
    assert await items(BRANDS) == []
    runtime.settings.operator_keys["editor"].brand_ids = [brand_id]
    assert await items(PROJECTS) == rows[:1]
    assert await items(BRANDS) == [{"id": brand_id, "name": "甲品牌"}]
    denied = await client.get(PROJECTS, params={"brand_id": other["brand_id"]})
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "forbidden"
    assert (await client.get(f"{PROJECTS}/{other['project_id']}")).status_code == 403
    denied = await client.post(PROJECTS, json={"brief": brief, "brand_name": "新品牌"})
    assert denied.status_code == 403 and "请选择" in denied.json()["error"]["message"]

    reused = await create(brand_id=brand_id)
    assert reused["brand_id"] == brand_id
    await drain()
    assert [row["id"] for row in await items(PROJECTS, brand_id=brand_id)] == [reused["project_id"], first_id]
    client.headers.update({"X-Operator-Id": "admin", "X-API-Key": "test-admin"})
    assert await items(BRANDS) == brands


async def test_mock_project_and_brand_lists(monkeypatch):
    settings = Settings(_env_file=None, LLM_PROVIDER="local", IMAGE_PROVIDER="local", OPERATOR_KEYS={})
    monkeypatch.setattr(mock, "get_settings", lambda: settings)
    runtime = mock.MockRuntime()
    monkeypatch.setattr(app.state, "runtime", runtime, raising=False)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await check_lists(client, runtime, runtime.queue.join)
    finally:
        await runtime.close()


async def test_postgres_project_and_brand_lists(client, runtime):
    await check_lists(client, runtime, lambda: drain_worker(runtime))
