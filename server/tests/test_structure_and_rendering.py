import io

import pytest
from PIL import Image

from app.core.graph import NODE_FUNCTIONS
from app.core.channels.xiaohongshu.planning import needs_health_notice, plan_failure_reasons
from app.core.channels.xiaohongshu.production import plan_xhs
from app.core.state import AgentState
from app.infrastructure.models import LocalLLM
from app.infrastructure.rendering import CardRenderer
from app.config import Settings


def test_state_and_graph_follow_architecture_contract():
    assert set(AgentState.__annotations__) == {
        "project_id", "brief", "topic_batch", "selected_topic_id", "source_set_id",
        "draft_version_id", "check_result", "pending_action", "review_decision",
        "approved_version_id", "xhs_result", "wechat_result",
        "release_id", "publish_plan", "publish_confirmation",
    }
    assert set(NODE_FUNCTIONS) == {
        "propose_topics", "choose_topic", "prepare_sources", "write_draft", "verify_draft",
        "review_draft", "update_sources", "revise_draft", "approve_version", "build_xhs",
        "build_wechat", "collect_outputs", "await_retry", "repair_outputs", "prepare_preview",
        "review_release",
    }


@pytest.mark.asyncio
async def test_offline_model_creates_five_openable_chinese_cards():
    llm = LocalLLM()
    brief = {"species": "猫", "requirements": "航空箱出门", "audience": "新手"}
    topics = await llm.generate_topics(brief, [], 1)
    manuscript = await llm.write_draft(brief, topics[0])
    plan = await plan_xhs(llm, brief, manuscript)
    assert plan["planning_source"] == "local"
    assert not plan_failure_reasons(plan, manuscript, brief)
    assert [card["kind"] for card in plan["cards"]] == ["cover", "summary", "summary", "summary", "closing"]
    assert 10 <= len(plan["title"]) <= 18
    assert 6 <= len(set(plan["tags"])) <= 8
    assert plan["caption"].endswith("？")
    assert "兽医" not in plan["caption"]
    assert plan["cards"][0]["visual_brief"]["subject"] == plan["cards"][-1]["visual_brief"]["subject"]
    assert "收藏" in plan["cards"][-1]["text"] and "关注" in plan["cards"][-1]["text"]
    renderer = CardRenderer(Settings().font_path)
    for card in plan["cards"]:
        visual = card["visual_brief"]
        assert {"subject", "action", "setting", "props", "mood", "composition", "avoid"} <= visual.keys()
        assert card["text"] not in str(visual)
        assert card["source_excerpt"] in manuscript["body"]
        content, metadata = renderer.render(card)
        image = Image.open(io.BytesIO(content))
        image.verify()
        assert image.size == (1080, 1440)
        assert metadata["text_overflow"] is False


def test_health_notice_triggers_independently():
    ordinary = {"title": "日常照护", "body": "准备饮水。"}
    assert not needs_health_notice(ordinary)
    assert needs_health_notice({**ordinary, "claims": [{"risk": "medical"}]})
    assert needs_health_notice({**ordinary, "body": "本文不能替代专业兽医诊疗。"})
    assert needs_health_notice({**ordinary, "title": "猫咪体检准备"})
    assert needs_health_notice(ordinary, {"requirements": "整理驱虫记录"})


async def test_health_plan_keeps_approved_claim_and_care_notice():
    llm = LocalLLM()
    brief = {"species": "猫", "requirements": "疫苗接种间隔"}
    manuscript = await llm.write_draft(brief, {"title": "疫苗接种间隔"})
    plan = await plan_xhs(llm, brief, manuscript)
    assert not plan_failure_reasons(plan, manuscript, brief)
    assert len(plan["cards"]) == 6
    assert manuscript["claims"][-1]["text"] in plan["cards"][-2]["text"]
    assert "不能替代专业兽医诊疗" in plan["cards"][-1]["text"]
    assert "及时就医" in plan["cards"][-1]["text"]
    plan["cards"][-1]["text"] = "先收藏，关注我一起学养宠。"
    assert set(plan_failure_reasons(plan, manuscript, brief)) == {6}


async def test_plan_rejects_bad_excerpt_or_visual_on_affected_pages():
    manuscript = {
        "title": "毛发梳理",
        "body": "# 毛发梳理\n\n## 先选梳子\n\n准备圆头梳子。\n\n## 饮水\n\n保持水碗干净。\n\n## 休息\n\n留出安静的休息角落。",
        "claims": [],
    }
    plan = await plan_xhs(LocalLLM(), {"species": "狗"}, manuscript)
    assert not plan_failure_reasons(plan, manuscript)
    assert "梳子" in plan["cards"][1]["visual_brief"]["props"][0]
    assert "水碗" in plan["cards"][2]["visual_brief"]["props"][0]
    plan["cards"][1]["source_excerpt"] = "没有出现在稿子里的内容"
    plan["cards"][2]["visual_brief"]["action"] = plan["cards"][2]["text"]
    del plan["cards"][3]["visual_brief"]["avoid"]
    assert set(plan_failure_reasons(plan, manuscript)) == {2, 3, 4}
    plan["cards"].pop()
    assert set(plan_failure_reasons(plan, manuscript)) == {1, 2, 3, 4}

