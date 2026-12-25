"""只把画面描述交给生图服务，标题、正文与品牌交由模板排版。"""

from typing import Any


def build_image_prompt(card: dict[str, Any], character: str, column: str = "", *, medical: bool = False) -> str:
    """根据已审画面简报构建单页插画提示词。固定形象优先于简报中的个体特征。"""
    brief = card["visual_brief"]
    cover = card["kind"] == "cover"
    props = brief["props"]
    if isinstance(props, list):
        props = "、".join(props[:2 if cover else 1])

    # 画布与模板等比例。预留的负空间由 Pillow 填入文字，避免遮挡插画。
    if cover:
        placement = (
            "封面构图，插画占画面约50%–60%，主体在下半部偏右，宠物脸部较大，视线看向镜头。"
            "只搭配1–2个主题道具。顶部约35%保留干净负空间，留给两行大标题。"
        )
    else:
        placement = (
            "内页构图，插画占画面约20%–35%，集中在右侧栏的右下角。"
            "只表现一个知识点或一个道具，左侧和上部保留大面积干净负空间，留给清单和步骤。"
        )
    restrictions = [
        "无文字、无字母、无数字、无标志、无水印、无二维码、无对话框、无人物或人手。",
        "避免多余肢体、畸形爪子、错误物种特征、痛苦或惊恐表情。",
    ]
    if medical or "健康" in column:
        restrictions.append("避免注射、喂药、手术和诊断场景，不描绘病痛或治疗过程。")
    if "用品" in column or "测评" in column:
        restrictions.append("只画无品牌通用器物，不画带品牌包装的产品。")
    return "".join((
        "竖版3:4，现代扁平水彩宠物科普插画，柔和粉彩，奶油米色背景 #F7F3EA，"
        "深绿色 #254E45 与暖杏色 #E8A87C 点缀。不要写实摄影风。",
        f"固定宠物形象：{character}。保持毛色、花纹、配饰和体型一致。",
        f"主体：{brief['subject']}。动作：{brief['action']}。场景：{brief['setting']}。"
        f"道具：{props}。情绪：{brief['mood']}。构图：{brief['composition']}。"
        f"避免：{brief['avoid']}。",
        placement,
        "主体完整，底部留出页脚空间，留白区保持纯色。", *restrictions,
    ))
