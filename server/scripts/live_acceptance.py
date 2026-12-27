"""
HTTP 端到端验收脚本。

连接已经运行的服务，要求使用测试发布器。验证选题、退稿、修订、批准、双渠道预览、
手动导出及单个渠道回填。可通过 ACCEPTANCE_BASE_URL 指定测试地址。
配置密钥时通过环境变量 API_KEY 提供请求凭据，本机免密时留空。
"""

import asyncio
import io
import os
import sys
import zipfile

import httpx
from PIL import Image


BASE = os.getenv("ACCEPTANCE_BASE_URL", "http://127.0.0.1:8000")
API_KEY = os.getenv("API_KEY")
HEADERS = {"X-API-Key": API_KEY} if API_KEY else {}


async def wait_for(client: httpx.AsyncClient, project_id: str, task_type: str, timeout: float = 90.0) -> dict:
    """
    轮询项目进度，等待指定类型的人工待办。

    Args:
        client: 用于访问服务端的异步 HTTP 客户端。
        project_id: 本次创作任务的编号。
        task_type: 待办类型，决定客户端要展示的操作。
        timeout: 最长等待秒数。

    Returns:
        当前项目状态，超过时限时抛出断言错误。
    """
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        state = (await client.get(f"/api/v1/projects/{project_id}")).json()
        pending = state.get("pending_action")
        if pending and pending["type"] == task_type:
            return state
        await asyncio.sleep(0.4)
    raise AssertionError(f"等待 {task_type} 超时，最后状态: {state}")


async def wait_publications(client: httpx.AsyncClient, project_id: str, count: int) -> list[dict]:
    """
    等待发布记录登记完成。

    Args:
        client: 用于访问服务端的异步 HTTP 客户端。
        project_id: 本次创作任务的编号。
        count: 预期的发布记录数量。

    Returns:
        达到预期数量的渠道发布记录列表。
    """
    deadline = asyncio.get_event_loop().time() + 90
    while asyncio.get_event_loop().time() < deadline:
        items = (await client.get(f"/api/v1/projects/{project_id}/publications")).json()["items"]
        if len(items) >= count:
            return items
        await asyncio.sleep(0.4)
    raise AssertionError("等待发布记录超时")


async def main() -> int:
    """
    通过 HTTP 执行完整的手动发布验收。

    Returns:
        验收成功时返回 0，未满足预期时抛出断言错误。
    """
    async with httpx.AsyncClient(base_url=BASE, headers=HEADERS, timeout=30, trust_env=False) as client:
        health = await client.get("/health")
        assert health.status_code == 200, health.text
        print(f"[1] health ok: {health.json()}")

        assert health.json()["publisher"] == "test", "验收必须使用测试发布适配器"
        response = await client.post("/api/v1/projects", json={
            "brand_name": "线上验收品牌",
            "brief": {
                "brand_config_version": "brand-v1", "species": "猫",
                "audience": "第一次养猫的运营读者", "requirements": "第一次带猫出门，航空箱里该放什么",
            },
        })
        assert response.status_code == 202, response.text
        project_id = response.json()["project_id"]
        print(f"[2] project created: {project_id}")

        state = await wait_for(client, project_id, "topic_selection")
        task = state["pending_action"]
        print(f"[3] topic task: {task['id']}")
        batches = (await client.get(f"/api/v1/projects/{project_id}/topics")).json()["items"]
        batch = next(item for item in batches if item["id"] == task["target_id"])
        response = await client.post(
            f"/api/v1/projects/{project_id}/topics/{task['id']}/decision",
            json={"action": "select", "batch_id": batch["id"], "topic_id": batch["topics"][0]["id"]},
        )
        assert response.status_code == 202, response.text
        print("[4] topic selected")

        state = await wait_for(client, project_id, "draft_review")
        first_draft = state["latest_manuscript"]
        response = await client.post(
            f"/api/v1/projects/{project_id}/drafts/{state['pending_action']['id']}/decision",
            json={"action": "revise", "draft_version_id": first_draft["id"], "source_set_id": first_draft["source_set_id"], "feedback": "补充出门前的准备清单"},
        )
        assert response.status_code == 202, response.text
        state = await wait_for(client, project_id, "draft_review")
        second_draft = state["latest_manuscript"]
        assert second_draft["version_no"] == 2 and second_draft["parent_id"] == first_draft["id"]
        print(f"[5] revised to version {second_draft['version_no']}")

        response = await client.post(
            f"/api/v1/projects/{project_id}/drafts/{state['pending_action']['id']}/decision",
            json={"action": "approve", "draft_version_id": second_draft["id"], "source_set_id": second_draft["source_set_id"]},
        )
        assert response.status_code == 202, response.text
        state = await wait_for(client, project_id, "release_preview")
        release_id = state["latest_release"]["id"]
        print(f"[6] approved, release: {release_id}")

        preview = (await client.get(f"/api/v1/releases/{release_id}/preview")).json()
        assert preview["xhs"]["source_version_id"] == preview["wechat"]["source_version_id"] == second_draft["id"]
        assert 5 <= len(preview["xhs"]["images"]) <= 6
        assert "出门前的准备清单" in preview["wechat"]["article_html"]
        print(f"[7] preview ok: {len(preview['xhs']['images'])} cards + wechat article")

        response = await client.post(
            f"/api/v1/projects/{project_id}/releases/{state['pending_action']['id']}/decision",
            json={"action": "manual", "release_id": release_id, "channels": ["xhs", "wechat"],
                  "previewed": True, "previewed_product_ids": [preview["xhs_product_id"], preview["wechat_product_id"]]},
        )
        assert response.status_code == 202, response.text
        publications = await wait_publications(client, project_id, 2)
        print("[8] publications registered (manual)")

        for publication in publications:
            exported = await client.post(f"/api/v1/publications/{publication['id']}/export")
            assert exported.status_code == 201, exported.text
            archive_response = await client.get(exported.json()["download_url"])
            archive = zipfile.ZipFile(io.BytesIO(archive_response.content))
            if publication["channel"] == "xhs":
                pngs = [name for name in archive.namelist() if name.endswith(".png")]
                assert len(pngs) == len(preview["xhs"]["images"]), pngs
                image = Image.open(io.BytesIO(archive.read(pngs[0])))
                image.verify()
                assert image.size == (1080, 1440)
            else:
                article = archive.read("article.html").decode("utf-8")
                assert "出门前的准备清单" in article
            print(f"[9] {publication['channel']} export zip verified")

        xhs = next(item for item in publications if item["channel"] == "xhs")
        wechat = next(item for item in publications if item["channel"] == "wechat")
        response = await client.post(f"/api/v1/publications/{xhs['id']}/backfill", json={"url": "https://www.xiaohongshu.com/explore/acceptance-001"})
        assert response.status_code == 200 and response.json()["status"] == "succeeded"
        wechat_state = (await client.get(f"/api/v1/publications/{wechat['id']}")).json()
        assert wechat_state["status"] == "awaiting_backfill"
        print("[10] backfill ok: xhs succeeded, wechat awaiting")

        print("\nLIVE ACCEPTANCE PASSED")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
