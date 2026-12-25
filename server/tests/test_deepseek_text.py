"""离线验证 DeepSeek 文字请求及模拟工作流，不连接真实平台。"""

import json

import httpx
import pytest

from app.config import Settings
from app.core.channels.xiaohongshu.planning import local_plan
from app.core.errors import DomainError
from app.core.prompts.xiaohongshu import PLAN_XHS
from app.infrastructure.models import LocalLLM, build_llm
from app.mock import DEMO_BRIEF, MockRuntime


def test_blank_key_uses_local_model():
    settings = Settings(LLM_PROVIDER="auto", LLM_API_KEY="")
    assert isinstance(build_llm(settings), LocalLLM)


@pytest.mark.asyncio
async def test_mock_text_flow_with_deepseek(monkeypatch):
    settings = Settings(LLM_PROVIDER="auto", LLM_BASE_URL="https://api.deepseek.com",
                        LLM_MODEL="deepseek-flash", LLM_API_KEY="test-only", DASHSCOPE_API_KEY="")
    monkeypatch.setattr("app.mock.get_settings", lambda: settings)
    requests = []
    tasks = []

    def respond(request):
        assert request.url == "https://api.deepseek.com/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-only"
        payload = json.loads(request.content)
        assert payload["model"] == "deepseek-flash"
        assert payload["temperature"] == 0
        assert payload["thinking"] == {"type": "disabled"}
        assert payload["response_format"] == {"type": "json_object"}
        envelope = json.loads(payload["messages"][1]["content"])
        data = envelope["input"]
        requests.append(data)
        tasks.append(envelope["task"])
        if "batch_no" in data:
            result = {"topics": [{"title": f"候选题{i}", "angle": "出行", "reason": "实用"} for i in range(3)]}
        elif "视觉简报" in json.loads(payload["messages"][1]["content"])["task"] or "visual_brief" in json.loads(payload["messages"][1]["content"])["task"]:
            result = local_plan(data["brief"], data["manuscript"])
        else:
            assert "普通养宠稿" in json.loads(payload["messages"][1]["content"])["task"]
            result = {"title": "猫咪出行", "body": "# 猫咪出行\n\n## 准备\n\n带上软垫。\n\n## 途中\n\n保持平稳。建议咨询专业人士。本文仅供参考。",
                      "claims": [{"id": "claim-1", "text": "带上软垫。", "risk": "medical"},
                                 {"id": "claim-2", "text": "建议咨询专业人士。", "risk": "medical"}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    runtime = MockRuntime()
    await runtime.llm.client.aclose()
    runtime.llm.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        demo = await runtime.services.projects.create(DEMO_BRIEF, "示例品牌")
        runtime.demo_project_id = demo["project_id"]
        await runtime.queue.join()
        assert requests == []
        project = await runtime.services.projects.create(DEMO_BRIEF, "测试品牌")
        await runtime.queue.join()
        project_id = project["project_id"]
        state = await runtime.services.projects.get(project_id)
        assert state["status"] == "awaiting_decision", state.get("last_error")
        batch = (await runtime.services.topics.list_batches(project_id))[0]
        topic = batch["topics"][0]
        assert topic["title"] == "候选题0"
        payload = {"action": "select", "batch_id": batch["id"], "topic_id": topic["id"]}
        await runtime.services.reviews.submit(project_id, state["pending_action"]["id"], "select", payload,
                                               "operator", runtime.services.topics.validator("select", payload))
        await runtime.queue.join()
        draft = state["latest_manuscript"]
        assert draft["title"] == "猫咪出行"
        assert draft["body"].endswith("保持平稳。")
        assert draft["check_result"]["passed"]
        assert "approve" in state["allowed_actions"]
        payload = {"action": "revise", "draft_version_id": draft["id"], "source_set_id": draft["source_set_id"],
                   "feedback": "精简正文"}
        await runtime.services.reviews.submit(project_id, state["pending_action"]["id"], "revise", payload,
                                               "operator", runtime.services.evidence.validator("revise", payload))
        await runtime.queue.join()
        assert state["latest_manuscript"]["version_no"] == 2
        assert state["latest_manuscript"]["body"] == draft["body"]
        assert state["latest_manuscript"]["check_result"]["passed"]
        assert len(requests) == 3 and requests[-1]["feedback"] == "精简正文"
        assert requests[-1]["parent"]["body"] == draft["body"]
        assert "check_result" not in requests[-1]["parent"]
        plan = await runtime.llm.plan_xhs(DEMO_BRIEF, draft)
        assert plan["planning_source"] == "deepseek"
        assert len(requests) == 4
        assert tasks[-1] == PLAN_XHS
    finally:
        await runtime.close()


def make_deepseek_model():
    return build_llm(Settings(LLM_PROVIDER="auto", LLM_BASE_URL="https://api.deepseek.com",
                             LLM_MODEL="deepseek-flash", LLM_API_KEY="test-only"))


@pytest.mark.asyncio
async def test_deepseek_repairs_invalid_card_plan_once(monkeypatch):
    model = make_deepseek_model()
    manuscript = {"title": "猫咪出行", "body": "# 猫咪出行\n\n## 准备\n\n带上软垫。\n\n## 途中\n\n保持平稳。", "claims": []}
    valid = await LocalLLM().plan_xhs({"species": "猫"}, manuscript)
    invalid = {**valid, "cards": [*valid["cards"]]}
    invalid["cards"][1] = {**invalid["cards"][1], "source_excerpt": "不在稿件中的句子"}
    calls = []

    async def generate(task, payload):
        calls.append((task, payload))
        return invalid if len(calls) == 1 else valid

    monkeypatch.setattr(model, "_generate_json", generate)
    result = await model.plan_xhs({"species": "猫"}, manuscript)
    try:
        assert len(calls) == 2
        assert calls[0][0] == PLAN_XHS
        assert calls[1][1]["failed_pages"] == [2]
        assert "source_excerpt" in calls[1][1]["failure_reasons"]["2"][0]
        assert result["planning_source"] == "deepseek_repaired"
    finally:
        await model.close()


@pytest.mark.asyncio
async def test_deepseek_falls_back_after_one_failed_repair(monkeypatch):
    model = make_deepseek_model()
    manuscript = {"title": "猫咪出行", "body": "# 猫咪出行\n\n## 准备\n\n带上软垫。\n\n## 途中\n\n保持平稳。", "claims": []}
    invalid = {"title": "坏计划", "caption": "没有问题", "tags": [], "cards": []}
    calls = []

    async def generate(task, payload):
        calls.append(task)
        return invalid

    monkeypatch.setattr(model, "_generate_json", generate)
    result = await model.plan_xhs({"species": "猫"}, manuscript)
    try:
        assert len(calls) == 2
        assert result["planning_source"] == "local_fallback"
        assert 5 <= len(result["cards"]) <= 6
    finally:
        await model.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body,code", [
    (401, {"error": "test-only"}, "llm_api_error"),
    (200, {"choices": [{"message": {"content": "  "}}]}, "llm_invalid_response"),
    (200, {"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}, "llm_truncated"),
])
async def test_invalid_model_response_is_safe(status, body, code):
    model = build_llm(Settings(LLM_PROVIDER="auto", LLM_API_KEY="test-only"))
    await model.client.aclose()
    model.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body)))
    try:
        with pytest.raises(DomainError) as exc:
            await model.generate_topics(DEMO_BRIEF, [], 1)
        assert exc.value.code == code
        assert "test-only" not in str(exc.value)
    finally:
        await model.close()
