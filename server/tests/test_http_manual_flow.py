import io
import json
import zipfile

from PIL import Image

from conftest import approve_current, create_project, drain_worker, progress, reach_preview, select_first_topic


async def test_http_to_postgres_worker_graph_and_manual_exports(client, runtime):
    project_id = await create_project(client)
    await drain_worker(runtime)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "topic_selection"
    checkpoint = await runtime.graph.aget_state(runtime.runner.config(state["thread_id"]))
    assert "task_id" not in checkpoint.values["pending_action"]
    assert "batch_id" not in checkpoint.values["topic_batch"]

    await select_first_topic(client, runtime, project_id)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "draft_review"
    first_draft = state["latest_manuscript"]

    response = await client.post(
        f"/api/v1/projects/{project_id}/drafts/{state['pending_action']['id']}/decision",
        json={"action": "revise", "draft_version_id": first_draft["id"], "source_set_id": first_draft["source_set_id"], "feedback": "补充出门前的准备清单", "sources": []},
    )
    assert response.status_code == 202, response.text
    await drain_worker(runtime)
    state = await progress(client, project_id)
    second_draft = state["latest_manuscript"]
    assert second_draft["version_no"] == 2
    assert second_draft["parent_id"] == first_draft["id"]

    old_task_id = (await client.get(f"/api/v1/projects/{project_id}/reviews")).json()["items"][0]["review_task_id"]
    duplicate_old = await client.post(
        f"/api/v1/projects/{project_id}/drafts/{old_task_id}/decision",
        json={"action": "approve", "draft_version_id": first_draft["id"], "source_set_id": first_draft["source_set_id"]},
    )
    assert duplicate_old.status_code == 409

    await approve_current(client, runtime, project_id)
    state = await progress(client, project_id)
    assert state["pending_action"]["type"] == "release_preview"
    nodes = [run["node"] for run in state["node_stats"]]
    assert nodes.count("verify_draft") == 2
    assert nodes.count("choose_topic") == 1
    assert {"build_xhs", "build_wechat"} <= set(nodes)
    assert all(run["duration_ms"] >= 0 and run["tokens"] == 0 for run in state["node_stats"])
    release_id = state["latest_release"]["id"]
    preview = (await client.get(f"/api/v1/releases/{release_id}/preview")).json()
    assert preview["source_version_id"] == second_draft["id"]
    assert preview["xhs"]["id"] == preview["xhs_product_id"]
    assert preview["wechat"]["id"] == preview["wechat_product_id"]
    assert {"product_id", "package_version_id"}.isdisjoint(preview["xhs"])
    assert {"product_id", "document_version_id"}.isdisjoint(preview["wechat"])
    assert preview["xhs"]["source_version_id"] == preview["wechat"]["source_version_id"] == second_draft["id"]
    assert 5 <= len(preview["xhs"]["images"]) <= 6
    assert "出门前的准备清单" in preview["wechat"]["article_html"]

    for image_asset in preview["xhs"]["images"]:
        downloaded = await client.get(f"/api/v1/assets/{image_asset['id']}/download")
        assert downloaded.status_code == 200
        image = Image.open(io.BytesIO(downloaded.content))
        image.verify()
        assert image.size == (1080, 1440)

    task_id = state["pending_action"]["id"]
    manual_payload = {
        "action": "manual", "release_id": release_id, "channels": ["xhs", "wechat"],
        "previewed": True, "previewed_product_ids": [preview["xhs_product_id"], preview["wechat_product_id"]],
    }
    response = await client.post(f"/api/v1/projects/{project_id}/releases/{task_id}/decision", json=manual_payload)
    assert response.status_code == 202, response.text
    await drain_worker(runtime)
    publications = (await client.get(f"/api/v1/projects/{project_id}/publications")).json()["items"]
    assert len(publications) == 2
    auto_jobs = await runtime.db.fetch_all("SELECT * FROM jobs WHERE job_type = 'publication'")
    assert auto_jobs == []

    for publication in publications:
        exported = await client.post(f"/api/v1/publications/{publication['id']}/export")
        assert exported.status_code == 201, exported.text
        body = exported.json()
        archive_response = await client.get(body["download_url"])
        archive = zipfile.ZipFile(io.BytesIO(archive_response.content))
        if publication["channel"] == "xhs":
            assert len([name for name in archive.namelist() if name.endswith(".png")]) == len(preview["xhs"]["images"])
            assert "caption.txt" in archive.namelist()
        else:
            article = archive.read("article.html").decode("utf-8")
            assert "出门前的准备清单" in article

    xhs = next(item for item in publications if item["channel"] == "xhs")
    wechat = next(item for item in publications if item["channel"] == "wechat")
    backfilled = await client.post(f"/api/v1/publications/{xhs['id']}/backfill", json={"url": "https://www.xiaohongshu.com/explore/test-note-001"})
    assert backfilled.status_code == 200, backfilled.text
    assert backfilled.json()["status"] == "succeeded"
    remaining = await client.get(f"/api/v1/publications/{wechat['id']}")
    assert remaining.json()["status"] == "awaiting_backfill"
    assert remaining.json()["manual_url"] is None

