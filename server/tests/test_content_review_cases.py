from conftest import approve_current, create_project, drain_worker, progress, select_first_topic


async def test_conflict_blocks_current_claim_and_revised_claim_needs_new_evidence(client, runtime):
    project = await create_project(client, column="宠物健康科普", requirements="疫苗接种间隔")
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
    newer = await runtime.services.manuscripts.write(project, {"species": "猫", "column": "宠物健康科普", "requirements": "疫苗接种间隔"}, {"title": "疫苗接种间隔"}, current,
                                                      parent_id=draft["id"], feedback="补充描述")
    checked = await service.verify(project, newer["id"], current, {"species": "猫"})
    assert "missing_verified_veterinary_evidence" in [i["code"] for i in checked["check_result"]["issues"]]


async def test_bad_card_plan_can_be_repaired_and_wechat_list_can_be_rendered(client, runtime, monkeypatch):
    llm = runtime.services.xhs.llm
    write = llm.write_draft
    async def with_list(*args):
        result = await write(*args)
        result["body"] += "\n\n## 准备清单\n\n- 清洁用品"
        return result
    monkeypatch.setattr(llm, "write_draft", with_list)
    plan = llm.plan_xhs
    calls = 0
    async def with_bad_excerpt(*args):
        nonlocal calls
        result = await plan(*args)
        calls += 1
        if calls == 1:
            result["cards"][1]["source_excerpt"] = "原稿不存在的段落"
        return result
    monkeypatch.setattr(llm, "plan_xhs", with_bad_excerpt)
    project = await create_project(client)
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project)
    await approve_current(client, runtime, project)
    task = (await progress(client, project))["pending_action"]
    assert task["type"] == "generation_retry"
    assert task["payload"]["wechat_ready"]
    assert task["payload"]["xhs_failed_pages"] == [2]
    reply = await client.post(f"/api/v1/projects/{project}/retries/{task['id']}/decision",
                              json={"action": "retry", "approved_version_id": task["target_id"]})
    assert reply.status_code == 202
    await drain_worker(runtime)
    assert (await progress(client, project))["pending_action"]["type"] == "release_preview"
    assert calls == 2
