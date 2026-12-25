import io

import pytest
from PIL import Image

from app.core.graph import NODE_FUNCTIONS
from app.core.state import AgentState
from app.infrastructure.models import LocalLLM
from app.infrastructure.rendering import CardRenderer
from app.config import Settings


def test_state_and_graph_follow_architecture_contract():
    assert set(AgentState.__annotations__) == {
        "project_id", "brief", "topic_batch", "selected_topic_id", "source_set_id",
        "draft_version_id", "check_result", "pending_action", "review_decision",
        "approved_version_id", "xhs_result", "wechat_result", "generation_status",
        "release_id", "publish_plan", "publish_confirmation", "publication_ids",
    }
    assert set(NODE_FUNCTIONS) == {
        "propose_topics", "choose_topic", "prepare_sources", "write_draft", "verify_draft",
        "review_draft", "update_sources", "revise_draft", "approve_version", "build_xhs",
        "build_wechat", "collect_outputs", "await_retry", "repair_outputs", "prepare_preview",
        "review_release", "register_publications",
    }


@pytest.mark.asyncio
async def test_offline_model_creates_four_openable_chinese_cards():
    llm = LocalLLM()
    brief = {"column": "科学养宠知识", "species": "猫", "requirements": "航空箱出门", "audience": "新手"}
    topics = await llm.generate_topics(brief, [], 1)
    manuscript = await llm.write_draft(brief, topics[0])
    plan = await llm.plan_xhs(brief, manuscript)
    assert len(plan["cards"]) == 4
    renderer = CardRenderer(Settings().font_path)
    for card in plan["cards"]:
        content, metadata = renderer.render(card)
        image = Image.open(io.BytesIO(content))
        image.verify()
        assert image.size == (1080, 1440)
        assert metadata["text_overflow"] is False

