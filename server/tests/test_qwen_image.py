"""使用测试图片验证千问配图和失败页重试。"""

import io
import json

import httpx
import pytest
from PIL import Image

from app.config import Settings
from app.infrastructure.models.image import QwenImage
from conftest import TEST_BRIEF


@pytest.mark.asyncio
async def test_qwen_image_retry(runtime, monkeypatch):
    settings = Settings(_env_file=None, DASHSCOPE_API_KEY="test-only")
    generator = QwenImage(settings)
    service = runtime.services.xhs
    monkeypatch.setattr(service.renderer, "generator", generator)
    prompts = []
    picture = io.BytesIO()
    Image.new("RGB", (1152, 1536), "purple").save(picture, "PNG")

    def respond(request):
        if request.method == "GET":
            assert "Authorization" not in request.headers
            return httpx.Response(200, content=picture.getvalue())
        assert request.url == settings.image_base_url + "/images/generations"
        assert request.headers["Authorization"] == "Bearer test-only"
        assert request.extensions["timeout"]["read"] == 600
        payload = json.loads(request.content)
        assert payload["model"] == "qwen-image-3.0"
        assert payload["size"] == "1152x1536" and payload["watermark"] is False
        prompts.append(payload["prompt"])
        if len(prompts) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"url": "https://images.example.org/card.png"}]})

    await generator.client.aclose()
    generator.client = httpx.AsyncClient(transport=httpx.MockTransport(respond), timeout=600.0)
    try:
        project = await runtime.services.projects.create(TEST_BRIEF, "测试品牌")
        project_id = project["project_id"]
        source_set = await runtime.services.evidence.create_initial(project_id, TEST_BRIEF)

        async def write_draft(*args):
            return {
                "title": "宠物出门", "body": "# 宠物出门\n\n## 准备\n\n准备航空箱。\n\n## 途中\n\n保持平稳。",
                "claims": [],
            }

        monkeypatch.setattr(service.llm, "write_draft", write_draft)
        draft = await service.manuscripts.write(project_id, TEST_BRIEF, {"title": "宠物出门"}, source_set)
        args = (project_id, project["brand_id"], TEST_BRIEF, draft["id"], {"draft_version_id": draft["id"], "passed": True})
        result = await service.build(*args)
        assert result["status"] == "failed"
        assert result["failed_pages"] == [2]
        assert len(prompts) == 5
        assert "航空箱" in prompts[1] and "准备航空箱。" not in prompts[1]
        retried = await service.build(*args, previous=result)
        assert retried["status"] == "ready"
        assert len(prompts) == 6 and prompts[-1] == prompts[1]
        for asset in retried["images"]:
            assert asset["metadata"]["image_model"] == "qwen-image-3.0"
            assert asset["metadata"]["ai_generated"]
            assert asset["metadata"]["image_prompt"] == prompts[asset["page_no"] - 1]
            assert "test-only" not in json.dumps(asset["metadata"])
            raw = service.storage.read_bytes(asset["relative_path"])
            with Image.open(io.BytesIO(raw)) as card:
                assert card.size == (1080, 1440)
                assert card.getpixel((850, 1100)) == (128, 0, 128)
        assert retried["images"][0]["sha256"] == result["images"][0]["sha256"]
    finally:
        await generator.client.aclose()


@pytest.mark.asyncio
async def test_wan_native_request_and_timeout():
    settings = Settings(_env_file=None, IMAGE_PROVIDER="dashscope", IMAGE_MODEL="wan2.7-image",
                        IMAGE_TIMEOUT_SECONDS=45, DASHSCOPE_API_KEY="test-only")
    generator = QwenImage(settings)
    picture = io.BytesIO()
    Image.new("RGB", (16, 20), "green").save(picture, "PNG")

    def respond(request):
        if request.method == "GET":
            assert "Authorization" not in request.headers
            return httpx.Response(200, content=picture.getvalue())
        assert request.url.path == "/api/v1/services/aigc/multimodal-generation/generation"
        assert request.extensions["timeout"]["read"] == 45
        payload = json.loads(request.content)
        assert payload["model"] == settings.image_model
        assert payload["parameters"] == {"size": "1152*1536", "watermark": False, "n": 1}
        assert payload["input"]["messages"][0]["content"] == [{"text": "无文字插画"}]
        parts = [{"image": "https://images.example.org/wan.png", "type": "image"}]
        return httpx.Response(200, json={"output": {"choices": [{"message": {"content": parts}}]}})

    await generator.client.aclose()
    generator.client = httpx.AsyncClient(transport=httpx.MockTransport(respond), timeout=settings.image_timeout_seconds)
    try:
        assert (await generator.generate("无文字插画")).size == (16, 20)
    finally:
        await generator.client.aclose()


def test_image_provider_without_key_or_forced_local():
    assert Settings(_env_file=None, IMAGE_PROVIDER="dashscope", DASHSCOPE_API_KEY="").active_image_model == "local"
    assert Settings(_env_file=None, IMAGE_PROVIDER="local", DASHSCOPE_API_KEY="test-only").active_image_model == "local"
