from conftest import create_project, drain_worker, progress, reach_preview


async def test_rollback_five_stages(client, runtime):
    project_id = await create_project(client)
    base = f"/api/v1/projects/{project_id}"
    preview = await reach_preview(client, runtime, project_id)
    release = preview["latest_release"]
    task = preview["pending_action"]
    response = await client.post(f"{base}/releases/{task['id']}/decision", json={
        "action": "manual", "release_id": release["id"], "channels": ["xhs", "wechat"],
        "previewed": True, "previewed_product_ids": [release["xhs_product_id"], release["wechat_product_id"]],
    })
    assert response.status_code == 202
    await drain_worker(runtime)
    state = await progress(client, project_id)
    assert set(state["rollback_stages"]) == {"brief", "topics", "draft", "preview", "publications"}
    assert (await client.post(f"{base}/rollback", json={
        "thread_id": state["thread_id"], "stage": "write_draft",
    })).status_code == 422
    assert (await client.post(f"{base}/replay", json={})).status_code == 404
    old_publications = await runtime.services.publishing.list_publications(project_id)

    for stage in ("publications", "preview", "draft", "topics", "brief"):
        body = {"thread_id": state["thread_id"], "stage": stage}
        response = await client.post(f"{base}/rollback", json=body)
        assert response.status_code == 200, response.text
        assert (await client.post(f"{base}/rollback", json=body)).status_code == 409
        await drain_worker(runtime)
        state = await progress(client, project_id)
        if stage == "brief":
            assert state["status"] == "editing"
            assert state["rollback_stages"] == ["brief"]
            assert not await runtime.services.topics.list_batches(project_id)
            break
        graph = await runtime.graph.aget_state(runtime.runner.config(state["thread_id"]))
        if stage != "publications":
            assert graph.values["pending_action"]["id"] == state["pending_action"]["id"]
        publications = await runtime.services.publishing.list_publications(project_id)
        if stage == "publications":
            assert state["status"] == "awaiting_export"
            assert len(publications) == 2
            assert publications[0]["id"] != old_publications[0]["id"]
        else:
            assert not publications
        if stage == "preview":
            assert state["pending_action"]["id"] != task["id"]
            assert state["latest_release"]["id"] == release["id"]
            assert (await client.post(f"{base}/releases/{task['id']}/decision", json={
                "action": "manual", "release_id": release["id"], "channels": ["xhs", "wechat"],
                "previewed": True, "previewed_product_ids": [release["xhs_product_id"], release["wechat_product_id"]],
            })).status_code == 404
        if stage == "draft":
            assert state["latest_manuscript"]["status"] == "checked"
            assert state["latest_release"] is None
            assert not await runtime.services.projects.list_products(project_id)
        if stage == "topics":
            assert state["latest_manuscript"] is None
            assert not await runtime.services.reviews.history(project_id)

    brief = {**state["brief"], "requirements": "猫咪日常饮食"}
    response = await client.post(f"{base}/brief", json={"thread_id": state["thread_id"], "brief": brief})
    assert response.status_code == 202
    await drain_worker(runtime)
    state = await progress(client, project_id)
    assert state["brief"] == brief
    assert state["pending_action"]["type"] == "topic_selection"
