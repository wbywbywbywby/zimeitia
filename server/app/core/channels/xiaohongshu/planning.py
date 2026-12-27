"""小红书图文规划与校验。只读取已审稿，不访问外部模型或渲染器。"""

import re
from typing import Any

from app.core.clinical import DISCLAIMER, HEALTH_TOPIC, is_clinical, strip_generic_advice
from app.core.errors import require


VISUAL_FIELDS = ("subject", "action", "setting", "mood", "composition", "avoid")
BOUNDARY = "不能替代专业兽医诊疗"
WHEN_TO_SEEK_CARE = re.compile(r"(?:持续|加重|恶化|出现|异常|症状|不适|疼痛|无法|突然).{0,24}(?:就医|就诊|联系兽医)")


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def needs_health_notice(manuscript: dict[str, Any], brief: dict[str, Any] | None = None) -> bool:
    """根据主张、正文和选题保留健康内容的就医边界。"""
    if any(claim.get("risk") == "medical" for claim in manuscript.get("claims", [])):
        return True
    if BOUNDARY in manuscript["body"] or WHEN_TO_SEEK_CARE.search(manuscript["body"]):
        return True
    subject = f"{manuscript.get('title', '')} {(brief or {}).get('requirements', '')}"
    return bool(HEALTH_TOPIC.search(subject))


def normalize_plan(plan: dict, manuscript: dict, brief: dict) -> dict:
    """普通养宠内容去掉多余的就医提示，缺失字段交给计划校验处理。"""
    cards = plan.get("cards")
    if not isinstance(cards, list) or needs_health_notice(manuscript, brief):
        return plan
    for item in [plan, *cards]:
        if not isinstance(item, dict):
            continue
        for field in ("title", "caption", "text"):
            if isinstance(item.get(field), str):
                item[field] = strip_generic_advice(item[field])
    return plan


def _visual_error(card: dict[str, Any]) -> str | None:
    visual = card.get("visual_brief")
    if not isinstance(visual, dict):
        return "visual_brief 必须为对象"
    missing = [key for key in VISUAL_FIELDS if not _has_text(visual.get(key))]
    if missing:
        return "visual_brief 字段缺失或为空：" + "、".join(missing)
    props = visual.get("props")
    if _has_text(props):
        props = [props]
    if not isinstance(props, list) or not all(_has_text(prop) for prop in props):
        return "visual_brief.props 必须是非空文字或由非空文字组成的列表"
    if len(props) > 2:
        return "visual_brief.props 最多包含两个道具"
    if card.get("kind") == "cover" and not props:
        return "封面至少需要一个道具"
    # 画面只描述可见的内容。禁忌列表允许出现诊疗术语。
    scene = " ".join([visual[key] for key in VISUAL_FIELDS if key != "avoid"] + props)
    if _has_text(card.get("text")) and card["text"].strip() in scene + visual["avoid"]:
        return "visual_brief 不得复制卡片正文"
    if is_clinical(scene, flagged=True):
        return "visual_brief 不能包含诊疗场景或结论"
    return None


def plan_failure_reasons(
    plan: dict[str, Any], manuscript: dict[str, Any], brief: dict[str, Any] | None = None
) -> dict[int, list[str]]:
    """按页返回修复原因，局部重试可直接使用失败页码。页数或顺序错误时整组重排，避免错配旧页。"""
    cards = plan.get("cards")
    if not isinstance(cards, list) or not cards:
        return {1: ["缺少卡片，必须提供5或6页"]}
    if len(cards) not in (5, 6):
        return {page: ["卡片总数必须为5或6页"] for page in range(1, len(cards) + 1)}
    if any(
        not isinstance(card, dict) or type(card.get("page")) is not int or card["page"] != page
        for page, card in enumerate(cards, 1)
    ):
        return {page: ["每页必须是卡片对象，page 从1开始连续递增"] for page in range(1, len(cards) + 1)}

    reasons = {}
    last = len(cards)
    for page, card in enumerate(cards, 1):
        errors = []
        kind = "cover" if page == 1 else "closing" if page == last else "summary"
        if card.get("kind") != kind:
            errors.append(f"第{page}页 kind 应为 {kind}")
        missing = [field for field in ("title", "text", "source_excerpt") if not _has_text(card.get(field))]
        if missing:
            errors.append("必填字段为空：" + "、".join(missing))
        if _has_text(card.get("source_excerpt")) and card["source_excerpt"] not in manuscript["body"]:
            errors.append("source_excerpt 必须逐字连续摘自已审稿件正文")
        visual_error = _visual_error(card)
        if visual_error:
            errors.append(visual_error)
        if page == 1 and _has_text(card.get("title")) and not 10 <= len(card["title"]) <= 18:
            errors.append("封面标题长度必须为10至18字")
        if page == last and _has_text(card.get("text")) and not all(word in card["text"] for word in ("收藏", "关注")):
            errors.append("总结页需要收藏提醒和温和关注引导")
        if errors:
            reasons[page] = errors

    if not _has_text(plan.get("title")):
        reasons.setdefault(1, []).append("总标题不能为空")
    if not _has_text(plan.get("caption")) or not plan["caption"].rstrip().endswith(("？", "?")):
        reasons.setdefault(1, []).append("caption 需以互动问题结尾，末尾必须是问号（？或?）")
    tags = plan.get("tags")
    if not isinstance(tags, list) or not 6 <= len(tags) <= 8:
        reasons.setdefault(1, []).append("tags 必须包含6至8个标签")
    elif not all(_has_text(tag) for tag in tags):
        reasons.setdefault(1, []).append("tags 中每个标签都必须是非空字符串")
    elif len({tag.strip().lstrip("#") for tag in tags}) != len(tags):
        reasons.setdefault(1, []).append("tags 不能重复")
    if needs_health_notice(manuscript, brief):
        text = "\n".join(card["text"] for card in cards if _has_text(card.get("text")))
        if BOUNDARY not in text or not WHEN_TO_SEEK_CARE.search(text):
            reasons.setdefault(last, []).append("健康内容必须保留兽医诊疗边界和明确何时就医提示")
    return reasons


# 离线模式把原文中的物件和动作映射为可画的场景，优先选用具体道具。
_SCENES = (
    ("免疫|疫苗|接种|就诊|用药|治疗|不适|体检|健康检查", "打开的空白记录夹", "安静地坐在记录夹旁", "明亮的家中"),
    ("准备清单|清洁用品", "出行收纳袋", "低头轻嗅收纳袋", "玄关"),
    ("软垫|适应练习", "柔软的坐垫", "在软垫上舒展身体", "温暖的休息区"),
    ("途中|出行|出门", "稳固的宠物箱", "安静地趴在箱内", "整洁的出行空间"),
    ("航空箱|装箱|箱门", "敞开的航空箱", "好奇地探头看向箱门", "安静的客厅"),
    ("猫砂|厕所", "开放式猫砂盆", "站在盆边观察周围", "清静的角落"),
    ("梳毛|毛发|梳子|梳理", "圆头梳子", "侧身露出柔软的背毛", "柔和日光下的房间"),
    ("饮水|水碗|喝水", "浅口水碗", "低头饮水", "整洁的饮水区"),
    ("食物|喂食|饮食|吃饭", "陶瓷食盆", "轻嗅食盆", "安静的进食区"),
    ("躲藏|休息|睡觉|独处", "半开放宠物窝", "在窝里放松休息", "安静的角落"),
    ("玩具|游戏|玩耍|互动", "布艺小球", "好奇地看着小球", "宽敞的活动区"),
    ("散步|牵引|遛狗", "牵引绳", "轻松地向前迈步", "绿荫步道"),
    ("群居|同伴|多猫|第二只猫", "两个独立的猫窝", "坐在自己的猫窝里", "有充足活动空间的客厅"),
)


def _visual(species: str, source: str, *, cover: bool = False) -> dict[str, Any]:
    prop, action, setting = "软垫", "自然地坐在垫上", "明亮的居家空间"
    for pattern, item, pose, place in _SCENES:
        if re.search(pattern, source):
            prop, action, setting = item, pose, place
            break
    return {
        "subject": f"同一只{species}",
        "action": "抬头看向镜头" if cover else action,
        "setting": setting,
        "props": [prop],
        "mood": "放松、好奇",
        "composition": "下半部近景，突出面部" if cover else "右下角小景，突出单个动作",
        "avoid": "杂乱背景、品牌包装、医疗操作",
    }


def _sections(body: str) -> list[tuple[str, str]]:
    """优先按小节取材，短稿按原句拆分，保留连续原文供核对。"""
    sections = []
    for block in re.split(r"\n(?=## )", body):
        heading, _, paragraph = block.partition("\n")
        title = heading.removeprefix("## ").strip()
        if not heading.startswith("#"):
            title, paragraph = "", block
        paragraph = paragraph.strip()
        if paragraph:
            sections.append((title, paragraph))
    if len(sections) < 3:
        sections = [(title, part.strip()) for title, paragraph in sections
                    for part in re.split(r"(?<=[。！？；])|\n", paragraph) if part.strip()]
    require(bool(sections), "empty_manuscript", "缺少可供规划的已审正文")
    return sections[:4]


def local_plan(brief: dict[str, Any], manuscript: dict[str, Any]) -> dict[str, Any]:
    """用已审段落生成清单。诊疗页优先保留原句、适用条件和就医提示。"""
    species = brief.get("species", "宠物")
    body = manuscript["body"]
    sections = _sections(body)
    medical = [claim["text"] for claim in manuscript.get("claims", []) if claim.get("risk") == "medical"]
    if medical and not any(medical[0] in paragraph for _, paragraph in sections):
        sections = sections[:3] + [("健康观察", medical[0])]
    topic = manuscript["title"].split("｜")[0].strip("。？?！")
    if "航空箱" in topic or ("出门" in topic and "航空箱" in body):
        title = f"{species}出门带什么？航空箱清单"
    elif medical and "疫苗" in body:
        title = f"{species}疫苗怎么安排？准备清单"
    elif "不适" in topic:
        title = f"{species}不舒服？观察记录清单"
    elif 10 <= len(topic) <= 18:
        title = topic + ("？" if manuscript["title"].endswith("？") else "")
    else:
        short_topic = re.split(r"[，：、？]", topic)[0]
        title = f"{short_topic[:12]}实用清单"
        if len(title) < 10:
            title = f"{species}的{short_topic}实用照护清单"
    title = title[:18]
    cover = _visual(species, title + body, cover=True)
    cards = [{
        "page": 1, "kind": "cover", "title": title, "text": "照着清单逐项检查",
        "source_excerpt": body.strip().splitlines()[0], "visual_brief": cover,
    }]
    notes, checklist = [], []
    for index, (heading, paragraph) in enumerate(sections, 1):
        sentences = [part.strip() for part in re.split(r"(?<=[。！？；])|\n", paragraph) if part.strip()]
        clinical = next((claim for claim in medical if claim in paragraph), None)
        action = clinical or next(
            (part for part in sentences if re.search(r"观察|保持|放入|避免|可以|建议|给它|打开", part)),
            sentences[0],
        )
        label = (heading or action.strip("。")[:12])[:14]
        if "愿意主动靠近航空箱" in action:
            label = "先观察是否主动靠近"
        elif "把箱门打开" in action:
            label = "提前打开箱门"
        elif "保持箱体稳定" in action:
            label = "途中保持箱体稳定"
        # 一页只围绕一个动作，长句按分句拆成可逐项执行的步骤。
        steps = [action] if clinical else re.split(r"[,，](?=给它|放在|让宠物|避免|再放入|按出行)", action)
        text = "\n".join(f"□ {step.strip('。')}" for step in steps)
        checklist.append(f"□ {label}")
        cards.append({
            "page": index + 1, "kind": "summary", "title": label, "text": text,
            "source_excerpt": paragraph, "visual_brief": _visual(species, heading + action),
        })
        notes.append(f"{index}. {label}\n{paragraph}")
    # 极短稿只使用观察问题扩展，不编造缺失的照护或诊疗结论。
    if len(cards) < 3:
        cards.append({
            "page": 3, "kind": "summary", "title": "准备前先检查",
            "text": f"看看家里有哪些物品能用在「{checklist[0][2:]}」这一步。",
            "source_excerpt": sections[0][1], "visual_brief": _visual(species, sections[0][1]),
        })
        notes.append("2. 准备前先检查\n" + cards[-1]["text"])
        checklist.append("□ 检查手边物品")
    if len(cards) < 4:
        cards.append({
            "page": 4, "kind": "summary", "title": "观察宠物的反应",
            "text": f"对照前两项，记下{species}的表现，哪一步还需要调整？",
            "source_excerpt": sections[-1][1], "visual_brief": _visual(species, sections[-1][1]),
        })
        notes.append("3. 观察宠物的反应\n" + cards[-1]["text"])
        checklist.append("□ 观察宠物的反应")
    notice = f"\n{DISCLAIMER}如有持续或加重的不适，请及时就医。" if needs_health_notice(manuscript, brief) else ""
    cards.append({
        "page": len(cards) + 1, "kind": "closing", "title": "照护清单，一起核对",
        "text": "\n".join(checklist) + notice + "\n先收藏，关注我一起学养宠。",
        "source_excerpt": sections[0][1], "visual_brief": {**cover, "composition": "右下角小景，复用封面形象"},
    })
    caption = f"{title}\n\n" + "\n\n".join(notes)
    if notice and (BOUNDARY not in caption or not WHEN_TO_SEEK_CARE.search(caption)):
        caption += notice
    caption += "\n\n你家宠物最需要哪一项？"
    tags = [f"#{species}", f"#{species}日常", f"#{topic[:10]}", "#养宠清单", "#科学养宠", "#新手养宠", "#宠物生活"]
    return {
        "title": title,
        "caption": caption,
        "tags": list(dict.fromkeys(tags)),
        "cards": cards,
        "planning_source": "local",
    }
