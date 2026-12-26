"""离线验证画面简报、负空间、版式和素材元数据。"""

import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.config import Settings
from app.core.channels.xiaohongshu.production import CardBatch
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
async def test_project_appearance_overrides_brand_only_for_this_batch(override, expected):
    brand = {"pet_appearances": {"猫": CHARACTER}}
    card = make_card("cover")
    batch = CardBatch(
        plan={"cards": [card]}, errors={}, reusable={}, brand=brand,
        brief={"species": "猫", "pet_appearance": override}, medical=False, evidence_count=0,
    )
    renderer = SimpleNamespace(render_card=AsyncMock(return_value=(b"", {})))
    await batch.render(renderer, card)
    assert renderer.render_card.call_args.kwargs["character"] == expected
    assert brand["pet_appearances"]["猫"] == CHARACTER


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
    for prompt in (build_image_prompt(card, CHARACTER, "宠物健康科普"),
                   build_image_prompt(card, CHARACTER, medical=True)):
        assert "避免注射、喂药、手术和诊断场景" in prompt
    supplies = build_image_prompt(card, CHARACTER, "宠物用品与产品测评")
    assert "无品牌通用器物" in supplies and "不画带品牌包装" in supplies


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
