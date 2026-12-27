"""使用测试图片验证千问配图和失败页重试。"""

import asyncio
import io
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from app.config import Settings
from app.core.channels.xiaohongshu import production
from app.infrastructure.models.image import QwenImage
from conftest import TEST_BRIEF


@pytest.mark.asyncio
async def test_qwen_image_retry(runtime, monkeypatch):
    settings = Settings(_env_file=None, DASHSCOPE_API_KEY="test-only")
    generator = QwenImage(settings)
    service = runtime.services.xhs
    monkeypatch.setattr(service.renderer, "generator", generator)
    prompts = []
    second_started = asyncio.Event()
    picture = io.BytesIO()
    Image.new("RGB", (1152, 1536), "purple").save(picture, "PNG")

    async def respond(request):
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
        if len(prompts) == 1:
            await asyncio.wait_for(second_started.wait(), timeout=5)
        elif len(prompts) == 2:
            second_started.set()
            await asyncio.sleep(0)
            assert len(prompts) == 2, "第三张图必须等到有空位再发起"
            return httpx.Response(503, json={"code": "ServiceUnavailable", "request_id": "gen-2"})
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
        plan_xhs = AsyncMock(wraps=production.plan_xhs)
        monkeypatch.setattr(production, "plan_xhs", plan_xhs)
        draft = await service.manuscripts.write(project_id, TEST_BRIEF, {"title": "宠物出门"}, source_set)
        args = (project_id, TEST_BRIEF, draft["id"], {"draft_version_id": draft["id"], "passed": True})
        result = await service.build(*args)
        assert result["status"] == "failed"
        assert result["failed_pages"] == [2]
        assert [asset["page_no"] for asset in result["images"]] == [1, 3, 4, 5]
        assert result["error"]["reasons"]["2"] == "生图请求失败（HTTP 503，错误码 ServiceUnavailable，请求 ID gen-2）"
        assert len(prompts) == 5
        assert "航空箱" in prompts[1] and "准备航空箱。" not in prompts[1]
        retried = await service.build(*args, previous=result)
        assert retried["status"] == "ready"
        assert retried["plan"] == result["plan"]
        plan_xhs.assert_awaited_once()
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


@pytest.mark.parametrize(("failure", "expected"), [
    ("gateway", "生图请求失败（HTTP 403，错误码 AccessDenied，请求 ID gen-1）"),
    ("compatible", "生图请求失败（HTTP 403，错误码 access_denied，请求 ID gen-2）"),
    ("html", "生图请求失败（HTTP 403）"),
    ("download", "图片下载请求失败（HTTP 403，请求 ID oss-1，生图请求 ID gen-3）"),
    ("gen_timeout", "生图超时，请重试"),
    ("download_timeout", "图片下载超时，请重试"),
])
async def test_image_error_stage_and_request_ids(failure, expected):
    settings = Settings(_env_file=None, DASHSCOPE_API_KEY="test-only")
    generator = QwenImage(settings)
    url = "https://images.example.org/card.png?signature=private"
    calls = []

    def respond(request):
        calls.append(request.method)
        if request.method == "GET":
            assert "Authorization" not in request.headers
            if failure == "download_timeout":
                raise httpx.ReadTimeout("下载超时", request=request)
            return httpx.Response(403, headers={"x-oss-request-id": "oss-1"}, text=url)
        if failure == "gen_timeout":
            raise httpx.ReadTimeout("生图超时", request=request)
        if failure == "gateway":
            return httpx.Response(403, json={"code": "AccessDenied", "request_id": "gen-1", "message": "test-only"})
        if failure == "compatible":
            return httpx.Response(403, headers={"x-request-id": "gen-2"}, json={"error": {"code": "access_denied"}})
        if failure == "html":
            return httpx.Response(403, text="<html>test-only</html>")
        return httpx.Response(200, json={"request_id": "gen-3", "data": [{"url": url}]})

    await generator.client.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as generator.client:
        with pytest.raises(ValueError) as exc:
            await generator.generate("测试插画")
    assert str(exc.value) == expected
    assert calls == (["POST", "GET"] if failure.startswith("download") else ["POST"])


def test_image_provider_without_key_or_forced_local():
    assert Settings(_env_file=None, IMAGE_PROVIDER="dashscope", DASHSCOPE_API_KEY="").active_image_model == "local"
    assert Settings(_env_file=None, IMAGE_PROVIDER="local", DASHSCOPE_API_KEY="test-only").active_image_model == "local"
