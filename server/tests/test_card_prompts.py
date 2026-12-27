"""离线验证画面简报、负空间、版式和素材元数据。"""

import io
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.config import Settings
from app.core.channels.xiaohongshu.planning import local_plan
from app.core.channels.xiaohongshu.production import prepare_cards, render_options
from app.infrastructure.models import LocalLLM
from app.infrastructure.rendering import CardRenderer, RenderError
from app.infrastructure.rendering.prompts import build_image_prompt


CHARACTER = "奶油色虎斑猫，戴浅绿色项圈"
BRIEF = {
    "subject": "同一只猫", "action": "探头嗅闻", "setting": "午后客厅",
    "props": ["航空箱", "软垫"], "mood": "好奇", "composition": "侧面近景", "avoid": "杂乱背景",
}


def make_card(kind):
    return {
        "kind": kind, "page": {"cover": 1, "summary": 2, "closing": 5}[kind],
        "title": "第一次带猫出门的准备清单",
        "text": "先让猫熟悉航空箱，再收拾出门用品。",
        "source_excerpt": "出门前先熟悉环境。", "visual_brief": BRIEF,
    }


@pytest.mark.parametrize("override, expected", [("黑猫，戴红色项圈", "黑猫，戴红色项圈"), (None, CHARACTER)])
def test_project_appearance_overrides_brand_only_for_this_batch(override, expected):
    brand = {"pet_appearances": {"猫": CHARACTER}}
    options = render_options({"species": "猫", "pet_appearance": override}, brand, {}, {}, 1)
    assert options["character"] == expected
    assert brand["pet_appearances"]["猫"] == CHARACTER


@pytest.mark.parametrize(
    ("version", "extra_page", "layout_error", "reused_pages"),
    [
        ("draft", False, False, {1, 3, 4, 5}),
        ("another-version", False, False, set()),
        ("draft", True, False, set()),
        ("draft", False, True, {1, 3, 4, 5}),
    ],
)
async def test_replanning_reuses_only_images_for_kept_cards(monkeypatch, version, extra_page, layout_error, reused_pages):
    brief = {"species": "猫"}
    manuscript = {"title": "宠物出门", "body": "准备航空箱。保持平稳。注意通风。"}
    plan = local_plan(brief, manuscript)
    fresh = deepcopy(plan)
    fresh["cards"][1]["text"] = "出发前再确认箱门是否固定。"
    if extra_page:
        fresh["cards"].insert(-1, {**fresh["cards"][2], "page": 5})
        fresh["cards"][-1]["page"] = 6
    previous = {
        "source_version_id": "draft", "plan": plan,
        "images": [{"page_no": page, "status": "ready", "metadata": {}} for page in range(1, 6)],
    }
    if layout_error:
        previous["error"] = {"reasons": {"2": RenderError.BODY_OVERFLOW}}
    else:
        # 旧版曾为文案校验失败的页面保留图片，重试时不能拿它配新文案。
        plan["cards"][1]["source_excerpt"] = "不在原稿中的文案"
    llm = LocalLLM()
    planner = AsyncMock(return_value=fresh)
    monkeypatch.setattr("app.core.channels.xiaohongshu.production.plan_xhs", planner)
    plan_after, errors, reusable = await prepare_cards(llm, brief, manuscript, version, previous)
    planner.assert_awaited_once_with(llm, brief, manuscript)
    assert not errors
    assert set(reusable) == reused_pages
    assert plan_after["cards"][1] == fresh["cards"][1]
    for page in reused_pages:
        assert plan_after["cards"][page - 1] == plan["cards"][page - 1]


def test_prompt_uses_only_visual_brief_and_fixed_appearance():
    card = make_card("cover")
    cover = build_image_prompt(card, CHARACTER)
    inner = build_image_prompt(make_card("summary"), CHARACTER)
    assert cover != inner
    assert "顶部约35%" in cover and "50%–60%" in cover and "视线看向镜头" in cover
    assert "右下角" in inner and "20%–35%" in inner and "左侧和上部" in inner
    assert "软垫" in cover and "软垫" not in inner
    for prompt in (cover, inner, build_image_prompt(make_card("closing"), CHARACTER)):
        assert CHARACTER in prompt and "负空间" in prompt
        assert all(card[key] not in prompt for key in ("title", "text", "source_excerpt"))
        assert all(value in prompt for value in BRIEF.values() if isinstance(value, str))
        for constraint in ("无文字", "无字母", "无数字", "无标志", "无水印", "无二维码",
                           "无对话框", "无人物或人手", "多余肢体", "畸形爪子", "错误物种特征", "惊恐"):
            assert constraint in prompt
        assert all(color in prompt for color in ("#F7F3EA", "#254E45", "#E8A87C"))


def test_prompt_adds_safety_constraints_for_health_and_products():
    card = make_card("summary")
    ordinary = build_image_prompt(card, CHARACTER)
    medical = build_image_prompt(card, CHARACTER, medical=True)
    assert "避免注射、喂药、手术和诊断场景" in medical
    assert "避免注射" not in ordinary
    for prompt in (ordinary, medical):
        assert "无品牌通用器物" in prompt and "不画带品牌包装" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["cover", "summary", "closing"])
async def test_card_uses_reserved_art_region_and_saves_metadata(kind):
    fake = SimpleNamespace(model="fake", parameters={"size": "1152x1536", "n": 1},
                           generate=AsyncMock(return_value=Image.new("RGB", (1152, 1536), "purple")))
    renderer = CardRenderer(Settings(_env_file=None).font_path, generator=fake)
    card = make_card(kind)
    png, metadata = await renderer.render_card(card, "猫", character=CHARACTER, page_count=5,
                                               evidence_hint="依据已核验，详见正文")
    assert metadata["visual_brief"] == BRIEF
    assert metadata["image_prompt"] == fake.generate.call_args.args[0]
    assert metadata["image_model"] == "fake" and metadata["ai_generated"] is True
    assert metadata["generation_parameters"] == fake.parameters
    with Image.open(io.BytesIO(png)) as image:
        assert image.size == (1080, 1440)
        assert image.getpixel((850, 900)) == (128, 0, 128)
        assert (image.getpixel((250, 900)) == (128, 0, 128)) == (kind == "cover")
        assert image.getpixel((850, 100)) != (128, 0, 128)
        assert image.getpixel((850, 1370)) != (128, 0, 128)
    _, local = renderer.render(card)
    assert local["visual_brief"] == BRIEF and local["ai_generated"] is False
    assert local["image_prompt"] == "" and local["generation_parameters"] == {}


@pytest.mark.asyncio
async def test_overflow_does_not_request_an_image():
    generator = SimpleNamespace(generate=AsyncMock())
    renderer = CardRenderer(Settings(_env_file=None).font_path, generator=generator)
    with pytest.raises(RenderError, match="正文溢出"):
        await renderer.render_card({**make_card("summary"), "text": "长正文" * 300}, "猫")
    generator.generate.assert_not_called()


@pytest.mark.asyncio
async def test_template_fallback_keeps_prompt_metadata_without_image_service():
    renderer = CardRenderer(Settings(_env_file=None).font_path)
    _, metadata = await renderer.render_card(make_card("cover"), "猫", character=CHARACTER)
    assert metadata["ai_generated"] is False
    assert metadata["image_model"] == "local"
    assert metadata["image_prompt"] == build_image_prompt(make_card("cover"), CHARACTER)
