import asyncio

import pytest

from app.core.channels.xiaohongshu import production
from app.core.errors import DomainError
from conftest import approve_current, create_project, drain_worker, progress, select_first_topic


@pytest.mark.parametrize("missing", ["locator", "scope"])
async def test_incomplete_evidence_blocks_approval(client, runtime, missing):
    project = await create_project(client, requirements="疫苗接种间隔")
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project)
    draft = (await client.get(f"/api/v1/projects/{project}/manuscripts")).json()["items"][0]
    claim = next(c for c in draft["claims"] if c["risk"] == "medical")
    source = {"title": "兽医指南", "source_type": "veterinary_guideline", "published_at": "2025-01-01",
              "excerpt": "测试原文", "applicable_species": ["猫"], "verified": True}
    link = {"claim_id": claim["id"], "locator": "第一段", "scope": "猫", "source": source}
    link[missing] = ""
    service = runtime.services.evidence
    set_id = await service.supplement(project, draft["id"], draft["source_set_id"], [link])
    result = await service.verify(project, draft["id"], set_id, {"species": "猫"})
    check = result["check_result"]
    assert not check["passed"]
    assert check["evidence_record_ids"] == []
    assert any(i["code"] == "missing_verified_veterinary_evidence" for i in check["issues"])
    payload = {"action": "approve", "draft_version_id": draft["id"], "source_set_id": set_id}
    async with runtime.db.transaction() as conn:
        with pytest.raises(DomainError, match="未通过核查") as exc:
            await service.validate_decision(conn, result["pending_action"], payload)
    assert exc.value.code == "evidence_blocked"


async def test_conflict_blocks_current_claim_and_revised_claim_needs_new_evidence(client, runtime):
    project = await create_project(client, requirements="疫苗接种间隔")
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project)
    draft = (await client.get(f"/api/v1/projects/{project}/manuscripts")).json()["items"][0]
    service = runtime.services.evidence
    claim = next(c for c in draft["claims"] if c["risk"] == "medical")
    source = {"title": "验收用资料", "source_type": "veterinary_guideline", "published_at": "2025-01-01",
              "excerpt": "测试原文", "applicable_species": ["猫"], "verified": True}
    link = {"claim_id": claim["id"], "locator": "第一段", "scope": "猫", "source": source}
    current = await service.supplement(project, draft["id"], draft["source_set_id"], [link])
    checked = await service.verify(project, draft["id"], current, {"species": "猫"})
    assert checked["check_result"]["passed"]
    conflict = {**link, "source": {**source, "verification_note": "冲突：两份资料适用范围不同"}}
    current = await service.supplement(project, draft["id"], current, [conflict])
    checked = await service.verify(project, draft["id"], current, {"species": "猫"})
    assert "conflicting_evidence" in [i["code"] for i in checked["check_result"]["issues"]]
    newer = await runtime.services.manuscripts.write(project, {"species": "猫", "requirements": "疫苗接种间隔"}, {"title": "疫苗接种间隔"}, current,
                                                      parent_id=draft["id"], feedback="补充描述")
    checked = await service.verify(project, newer["id"], current, {"species": "猫"})
    assert "missing_verified_veterinary_evidence" in [i["code"] for i in checked["check_result"]["issues"]]


async def test_sources_use_latest_draft_and_preserve_project_ownership(client, runtime):
    project = await create_project(client, requirements="疫苗接种间隔")
    other = await create_project(client)
    endpoint = f"/api/v1/projects/{project}/sources"
    empty = await client.get(endpoint)
    assert empty.status_code == 404
    assert empty.json()["error"]["code"] == "source_set_not_found"
    missing = await client.get("/api/v1/projects/missing/sources")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "project_not_found"

    await drain_worker(runtime)
    await select_first_topic(client, runtime, project)
    state = await progress(client, project)
    draft = state["latest_manuscript"]
    original = await client.get(endpoint)
    assert original.status_code == 200
    assert original.json()["id"] == draft["source_set_id"]

    foreign = await client.get(
        f"/api/v1/projects/{other}/sources", params={"source_set_id": draft["source_set_id"]}
    )
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "source_set_not_found"

    manuscript = await runtime.services.manuscripts.get(draft["id"])
    claim = next(item for item in manuscript["claims"] if item["risk"] == "medical")
    new_set_id = await runtime.services.evidence.supplement(project, draft["id"], draft["source_set_id"], [{
        "claim_id": claim["id"], "locator": "第一段", "scope": "猫", "source": {"title": "测试资料"},
    }])
    current = await client.get(endpoint)
    assert current.status_code == 200
    assert current.json()["id"] == new_set_id
    assert [item["title"] for item in current.json()["sources"]] == ["测试资料"]
    historical = await client.get(endpoint, params={"source_set_id": draft["source_set_id"]})
    assert historical.status_code == 200
    assert historical.json() == original.json()
    await runtime.services.manuscripts.write(
        project, state["brief"], {"title": draft["title"]}, draft["source_set_id"],
        parent_id=draft["id"], feedback="基于原资料改稿",
    )
    latest = await client.get(endpoint)
    assert latest.status_code == 200
    assert latest.json() == original.json()


async def test_supplement_rejects_foreign_claim_before_accepting_decision(client, runtime):
    project = await create_project(client, requirements="疫苗接种间隔")
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project)
    state = await progress(client, project)
    task = state["pending_action"]
    draft = state["latest_manuscript"]
    rejected = await client.post(
        f"/api/v1/projects/{project}/drafts/{task['id']}/decision",
        json={
            "action": "supplement", "draft_version_id": draft["id"], "source_set_id": draft["source_set_id"],
            "sources": [{
                "claim_id": "another-claim", "locator": "第一段", "scope": "猫",
                "source": {"title": "测试资料", "source_type": "other"},
            }],
        },
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "sources_required"
    assert (await progress(client, project))["pending_action"]["id"] == task["id"]
    assert await drain_worker(runtime) == 0
    decisions = await runtime.services.reviews.history(project)
    assert all(decision["review_task_id"] != task["id"] for decision in decisions)


async def test_concurrent_topic_decisions_share_one_resume_job(client, runtime):
    project = await create_project(client)
    await drain_worker(runtime)
    task = (await progress(client, project))["pending_action"]
    batch = (await runtime.services.topics.list_batches(project))[0]
    path = f"/api/v1/projects/{project}/topics/{task['id']}/decision"
    payload = {"action": "select", "batch_id": batch["id"], "topic_id": batch["topics"][0]["id"]}
    replies = await asyncio.gather(*(client.post(path, json=payload) for _ in range(2)))

    assert [reply.status_code for reply in replies] == [202, 202]
    accepted, duplicate = sorted((reply.json() for reply in replies), key=lambda item: item["duplicate"])
    assert accepted["status"] == "queued"
    assert accepted["duplicate"] is False
    assert duplicate == {**accepted, "status": "already_accepted", "duplicate": True}
    assert await drain_worker(runtime) == 1
    decisions = await runtime.services.reviews.history(project)
    assert [decision["id"] for decision in decisions] == [accepted["decision_id"]]


async def test_bad_card_plan_can_be_repaired_and_wechat_list_can_be_rendered(client, runtime, monkeypatch):
    llm = runtime.services.xhs.llm
    write = llm.write_draft
    async def with_list(*args):
        result = await write(*args)
        result["body"] += "\n\n## 准备清单\n\n- 清洁用品"
        return result
    monkeypatch.setattr(llm, "write_draft", with_list)
    plan = production.plan_xhs
    calls = 0
    async def with_bad_excerpt(*args):
        nonlocal calls
        result = await plan(*args)
        calls += 1
        if calls == 1:
            result["cards"][1]["source_excerpt"] = "原稿不存在的段落"
        return result
    monkeypatch.setattr(production, "plan_xhs", with_bad_excerpt)
    project = await create_project(client)
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project)
    await approve_current(client, runtime, project)
    task = (await progress(client, project))["pending_action"]
    assert task["type"] == "generation_retry"
    assert task["payload"]["wechat_ready"]
    assert task["payload"]["xhs_failed_pages"] == [2]
    outputs = (await client.get(f"/api/v1/projects/{project}/outputs")).json()["items"]
    failed = next(item for item in outputs if item["channel"] == "xhs")
    assert failed["error"]["reasons"] == {"2": "source_excerpt 必须逐字连续摘自已审稿件正文"}
    reply = await client.post(f"/api/v1/projects/{project}/retries/{task['id']}/decision",
                              json={"action": "retry", "approved_version_id": task["target_id"]})
    assert reply.status_code == 202
    await drain_worker(runtime)
    assert (await progress(client, project))["pending_action"]["type"] == "release_preview"
    assert calls == 2
