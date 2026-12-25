from app.config import Settings


async def test_personal_keys_and_brand_scope(client, runtime):
    runtime.settings.operator_keys = Settings(OPERATOR_KEYS={
        "editor": {"key": "editor-test-key", "role": "operator", "brand_ids": []},
        "reviewer": {"key": "reviewer-test-key", "role": "veterinary"},
    }).operator_keys
    brief = {"brand_config_version": "v1", "column": "宠物健康科普", "species": "猫",
             "audience": "新手", "requirements": "准备清单"}
    url = "/api/v1/projects"
    forged = {"X-Operator-Id": "reviewer", "X-API-Key": "editor-test-key"}
    assert (await client.post(url, json={"brief": brief}, headers=forged)).status_code == 401
    restricted = {"X-Operator-Id": "editor", "X-Operator-Role": "admin", "X-API-Key": "editor-test-key"}
    assert (await client.post(url, json={"brief": brief}, headers=restricted)).status_code == 403
    authorized = {"X-Operator-Id": "reviewer", "X-API-Key": "reviewer-test-key"}
    created = await client.post(url, json={"brief": brief}, headers=authorized)
    assert created.status_code == 202, created.text
    project = url + "/" + created.json()["project_id"]
    assert (await client.get(project, headers=restricted)).status_code == 403
    assert (await client.get(project, headers=authorized)).status_code == 200
