from app.bootstrap import create_runtime

from conftest import approve_current, create_project, drain_worker, progress, select_first_topic


async def select_topic_and_approve(client, runtime, project_id: str) -> dict:
    await select_first_topic(client, runtime, project_id)
    await approve_current(client, runtime, project_id)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "release_preview", state
    return state


async def test_restart_keeps_review_and_rejects_old_page(client, runtime):
    project_id = await create_project(client)
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project_id)
    state = await progress(client, project_id)
    first_draft = state["latest_manuscript"]
    await client.post(
        f"/api/v1/projects/{project_id}/drafts/{state['pending_action']['id']}/decision",
        json={"action": "revise", "draft_version_id": first_draft["id"], "source_set_id": first_draft["source_set_id"], "feedback": "补充出门前的准备清单"},
    )
    await drain_worker(runtime)
    state = await progress(client, project_id)
    second_draft = state["latest_manuscript"]
    assert second_draft["version_no"] == 2
    assert state["pending_action"]["type"] == "draft_review"
    assert state["pending_action"]["target_id"] == second_draft["id"]

    # 模拟服务重启：用全新连接池和检查点连接重建运行时，继续原线程
    restarted = await create_runtime(runtime.services.settings, setup_checkpoint=True)
    try:
        await drain_worker(restarted)
    finally:
        await restarted.close()
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "draft_review"
    assert state["latest_manuscript"]["id"] == second_draft["id"]

    # 旧页面（V1 的批准）不能放行新版
    stale = await client.post(
        f"/api/v1/projects/{project_id}/drafts/{state['pending_action']['id']}/decision",
        json={"action": "approve", "draft_version_id": first_draft["id"], "source_set_id": first_draft["source_set_id"]},
    )
    assert stale.status_code == 409
    state = await progress(client, project_id)
    assert state["latest_manuscript"]["id"] == second_draft["id"]
    assert state["latest_manuscript"]["status"] == "checked"


async def test_medical_claims_block_approval_until_verified_evidence(client, runtime):
    project_id = await create_project(client, requirements="疫苗接种间隔", species="猫")
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project_id)
    state = await progress(client, project_id)
    task = state["pending_action"]
    draft = state["latest_manuscript"]
    assert set(task["allowed_actions"]) == {"supplement", "revise"}

    blocked = await client.post(
        f"/api/v1/projects/{project_id}/drafts/{task['id']}/decision",
        json={"action": "approve", "draft_version_id": draft["id"], "source_set_id": draft["source_set_id"]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "evidence_blocked"

    # 补一条未核验资料：模型链接只能作为待核资料，仍然不能定稿
    await client.post(
        f"/api/v1/projects/{project_id}/drafts/{task['id']}/decision",
        json={
            "action": "supplement", "draft_version_id": draft["id"], "source_set_id": draft["source_set_id"],
            "sources": [{
                "claim_id": "claim-3",
                "locator": "常见问题页",
                "scope": "猫",
                "source": {"title": "某论坛疫苗讨论", "url": "https://example.com/vaccine-chat", "source_type": "other", "verified": False},
            }],
        },
    )
    await drain_worker(runtime)
    state = await progress(client, project_id)
    assert set(state["pending_action"]["allowed_actions"]) == {"supplement", "revise"}

    # 补已核验的兽医指南：通过核查，允许批准
    await client.post(
        f"/api/v1/projects/{project_id}/drafts/{state['pending_action']['id']}/decision",
        json={
            "action": "supplement", "draft_version_id": state["latest_manuscript"]["id"], "source_set_id": state["latest_manuscript"]["source_set_id"],
            "sources": [{
                "claim_id": "claim-3",
                "locator": "第3章 免疫建议 第2段",
                "scope": "猫；疫苗种类与间隔由兽医评估决定",
                "source": {
                    "title": "伴侣动物免疫实践指南", "url": "https://example.org/vet-guideline-2025",
                    "source_type": "veterinary_guideline", "published_at": "2025-01-15",
                    "excerpt": "定期免疫方案应由兽医根据个体暴露风险与健康状况评估后制定。",
                    "applicable_species": ["猫"], "verified": True, "verification_note": "已对照原文核对",
                },
            }],
        },
    )
    await drain_worker(runtime)
    state = await progress(client, project_id)
    assert state["pending_action"]["allowed_actions"] == ["approve", "revise"]
    await approve_current(client, runtime, project_id)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "release_preview"
    preview = (await client.get(f"/api/v1/releases/{state['latest_release']['id']}/preview")).json()
    xhs_text = " ".join(card["text"] for card in preview["xhs"]["cards"])
    assert "不能替代专业兽医诊疗" in xhs_text
    assert "不能替代专业兽医诊疗" in preview["wechat"]["article_html"]


async def test_single_page_failure_keeps_successful_pages_and_wechat(client, runtime):
    project_id = await create_project(client)
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project_id)
    runtime.services.xhs.renderer.fail_pages = {2}
    await approve_current(client, runtime, project_id)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "generation_retry", state
    outputs = (await client.get(f"/api/v1/projects/{project_id}/outputs")).json()["items"]
    xhs_row = next(item for item in outputs if item["channel"] == "xhs")
    wechat_row = next(item for item in outputs if item["channel"] == "wechat")
    assert wechat_row["status"] == "ready"
    assert xhs_row["status"] == "failed"
    assert xhs_row["error"]["failed_pages"] == [2]

    # 旧版快照包含派生状态，公众号成品使用 product_id。回滚后只重试失败页。
    await runtime.db.execute(
        "UPDATE workflow_stages SET state = state || jsonb_build_object("
        "'generation_status', 'partial_ready', 'wechat_result', "
        "((state->'wechat_result') - 'id') || jsonb_build_object('product_id', state->'wechat_result'->'id')) "
        "WHERE project_id = %s AND stage = 'preview'",
        (project_id,),
    )
    response = await client.post(f"/api/v1/projects/{project_id}/rollback", json={
        "thread_id": state["thread_id"], "stage": "preview",
    })
    assert response.status_code == 200
    await drain_worker(runtime)
    restored = await progress(client, project_id)
    assert restored["pending_action"]["type"] == "generation_retry"
    assert restored["pending_action"]["id"] != state["pending_action"]["id"]
    checkpoint = await runtime.runner.get_state(runtime.runner.config(restored["thread_id"]))
    assert "generation_status" not in checkpoint.values
    assert checkpoint.values["wechat_result"]["product_id"] == wechat_row["id"]
    state = restored
    runtime.services.xhs.renderer.fail_pages = set()
    retry_task = state["pending_action"]
    response = await client.post(
        f"/api/v1/projects/{project_id}/retries/{retry_task['id']}/decision",
        json={"action": "retry", "approved_version_id": retry_task["target_id"]},
    )
    assert response.status_code == 202, response.text
    await drain_worker(runtime)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "release_preview", state
    outputs = (await client.get(f"/api/v1/projects/{project_id}/outputs")).json()["items"]
    wechat_after = next(item for item in outputs if item["channel"] == "wechat")
    assert wechat_after["id"] == wechat_row["id"]
    preview = (await client.get(f"/api/v1/releases/{state['latest_release']['id']}/preview")).json()
    assert 5 <= len(preview["xhs"]["images"]) <= 6
    assert all(image["status"] == "ready" for image in preview["xhs"]["images"])


async def test_wechat_failure_retries_only_wechat(client, runtime, monkeypatch):
    project_id = await create_project(client)
    await drain_worker(runtime)
    await select_first_topic(client, runtime, project_id)
    storage = runtime.services.wechat.storage
    with monkeypatch.context() as patch:
        def fail_write(path, text):
            raise OSError("测试公众号文件写入失败")

        patch.setattr(storage, "write_text", fail_write)
        await approve_current(client, runtime, project_id)

    state = await progress(client, project_id)
    task = state["pending_action"]
    assert task["type"] == "generation_retry"
    assert task["payload"]["xhs_ready"] and not task["payload"]["wechat_ready"]
    outputs_url = f"/api/v1/projects/{project_id}/outputs"
    outputs = (await client.get(outputs_url)).json()["items"]
    assert next(item["error"] for item in outputs if item["channel"] == "wechat") == {
        "message": "测试公众号文件写入失败",
    }
    retry = await client.post(
        f"/api/v1/projects/{project_id}/retries/{task['id']}/decision",
        json={"action": "retry", "approved_version_id": task["target_id"]},
    )
    assert retry.status_code == 202, retry.text
    await drain_worker(runtime)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "release_preview"
    products = (await client.get(outputs_url)).json()["items"]
    assert [p for p in products if p["channel"] == "xhs"] == [p for p in outputs if p["channel"] == "xhs"]
    assert [p["status"] for p in products if p["channel"] == "wechat"] == ["failed", "ready"]


async def test_auto_publish_with_test_adapter_and_receipts(client, runtime):
    project_id = await create_project(client)
    await drain_worker(runtime)
    state = await select_topic_and_approve(client, runtime, project_id)
    release_id = state["latest_release"]["id"]
    preview = (await client.get(f"/api/v1/releases/{release_id}/preview")).json()
    accounts = (await client.get(f"/api/v1/projects/{project_id}/accounts")).json()["items"]
    account_ids = {item["channel"]: item["id"] for item in accounts}
    assert set(account_ids) == {"xhs", "wechat"}

    response = await client.post(
        f"/api/v1/projects/{project_id}/releases/{state['pending_action']['id']}/decision",
        json={
            "action": "auto", "release_id": release_id, "channels": ["xhs", "wechat"],
            "previewed": True, "previewed_product_ids": [preview["xhs_product_id"], preview["wechat_product_id"]],
            "confirm": True, "account_ids": account_ids,
        },
    )
    assert response.status_code == 202, response.text
    await drain_worker(runtime)
    publications = (await client.get(f"/api/v1/projects/{project_id}/publications")).json()["items"]
    assert {item["channel"] for item in publications} == {"xhs", "wechat"}
    for publication in publications:
        assert publication["mode"] == "auto"
        assert publication["status"] == "succeeded"
        assert publication["platform_task_id"].startswith("test_")
        assert publication["receipt"]["verified"] is True
    publisher = runtime.services.publishing.publisher
    assert sorted(publisher.submissions) == sorted(item["id"] for item in publications)
    jobs = await runtime.db.fetch_all("SELECT * FROM jobs WHERE job_type = 'publication'")
    assert all(job["status"] == "succeeded" for job in jobs)
    rollback = await client.post(
        f"/api/v1/projects/{project_id}/rollback",
        json={"thread_id": state["thread_id"], "stage": "topics"},
    )
    assert rollback.status_code == 409
    assert rollback.json()["error"]["code"] == "already_published"

    succeeded = publications[0]
    retry = await client.post(f"/api/v1/publications/{succeeded['id']}/retry")
    assert retry.status_code == 409
    refreshed = await client.post(f"/api/v1/publications/{succeeded['id']}/receipt")
    assert refreshed.status_code == 200
    assert refreshed.json()["status"] == "succeeded"


async def test_content_change_reopens_preview_and_invalidates_queued_plan(client, runtime):
    project_id = await create_project(client)
    await drain_worker(runtime)
    state = await select_topic_and_approve(client, runtime, project_id)
    release_id = state["latest_release"]["id"]
    preview = (await client.get(f"/api/v1/releases/{release_id}/preview")).json()
    accounts = (await client.get(f"/api/v1/projects/{project_id}/accounts")).json()["items"]
    account_ids = {item["channel"]: item["id"] for item in accounts}
    await client.post(
        f"/api/v1/projects/{project_id}/releases/{state['pending_action']['id']}/decision",
        json={
            "action": "auto", "release_id": release_id, "channels": ["xhs"],
            "previewed": True, "previewed_product_ids": [preview["xhs_product_id"], preview["wechat_product_id"]],
            "confirm": True, "account_ids": {"xhs": account_ids["xhs"]},
        },
    )
    await drain_worker(runtime, types={"workflow"})
    publications = (await client.get(f"/api/v1/projects/{project_id}/publications")).json()["items"]
    assert len(publications) == 1
    assert publications[0]["status"] == "queued"

    response = await client.post(
        f"/api/v1/projects/{project_id}/releases/{release_id}/replan",
        json={"reason": "运营更换了目标账号"},
    )
    assert response.status_code == 202, response.text
    await drain_worker(runtime)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "release_preview", state
    confirmations = await runtime.db.fetch_all("SELECT * FROM publish_confirmations WHERE project_id = %s", (project_id,))
    assert confirmations and confirmations[0]["valid"] is False
    publications = (await client.get(f"/api/v1/projects/{project_id}/publications")).json()["items"]
    assert publications[0]["status"] == "invalidated"
    jobs = await runtime.db.fetch_all("SELECT * FROM jobs WHERE job_type = 'publication' AND project_id = %s", (project_id,))
    assert all(job["status"] == "cancelled" for job in jobs)

    # 重新预览后改走手动导出，不再触发自动任务
    task = state["pending_action"]
    await client.post(
        f"/api/v1/projects/{project_id}/releases/{task['id']}/decision",
        json={"action": "manual", "release_id": release_id, "channels": ["xhs"], "previewed": True,
              "previewed_product_ids": [preview["xhs_product_id"], preview["wechat_product_id"]]},
    )
    await drain_worker(runtime)
    publications = (await client.get(f"/api/v1/projects/{project_id}/publications")).json()["items"]
    active = [item for item in publications if item["status"] != "invalidated"]
    assert len(active) == 1
    assert active[0]["mode"] == "manual"
    assert active[0]["status"] == "pending_export"


async def test_projects_are_isolated_and_regenerate_works(client, runtime):
    first = await create_project(client)
    second = await create_project(client)
    await drain_worker(runtime)
    first_state = await progress(client, first)
    second_state = await progress(client, second)
    assert first_state["pending_action"]["id"] != second_state["pending_action"]["id"]

    cross = await client.post(
        f"/api/v1/projects/{second}/topics/{first_state['pending_action']['id']}/decision",
        json={"action": "select", "batch_id": first_state["pending_action"]["target_id"], "topic_id": "topic_fake"},
    )
    assert cross.status_code == 404

    task = first_state["pending_action"]
    endpoint = f"/api/v1/projects/{first}/topics/{task['id']}/decision"
    invalid = await client.post(
        endpoint, json={"action": "select", "batch_id": task["target_id"], "topic_id": "topic_fake"},
    )
    assert invalid.status_code == 409
    assert invalid.json()["error"]["code"] == "topic_not_in_batch"
    response = await client.post(
        endpoint, json={"action": "regenerate", "batch_id": task["target_id"]},
    )
    assert response.status_code == 202, response.text
    await drain_worker(runtime)
    first_state = await progress(client, first)
    assert first_state["pending_action"]["type"] == "topic_selection"
    assert first_state["pending_action"]["target_id"] != task["target_id"]
    batches = (await client.get(f"/api/v1/projects/{first}/topics")).json()["items"]
    assert [batch["batch_no"] for batch in batches] == [1, 2]
    second_state = await progress(client, second)
    assert second_state["pending_action"]["type"] == "topic_selection"
    assert second_state["pending_action"]["id"] == second_state["pending_action"]["id"]
