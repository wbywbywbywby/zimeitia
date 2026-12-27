"""本地演示用的选题和稿件模板。"""

import re
from typing import Any

from app.core.clinical import HEALTH_TOPIC


class LocalLLM:
    """用于本地演示和重复验收的离线模型。"""

    async def generate_topics(
        self, brief: dict[str, Any], previous_titles: list[str], batch_no: int
    ) -> list[dict[str, str]]:
        """
        根据创作要求选择候选模板，同名历史标题追加新视角编号。

        Args:
            brief: 创作要求，包含物种、受众、写作要求等信息。
            previous_titles: 同一品牌历次生成过的标题。
            batch_no: 当前项目的候选批次序号。

        Returns:
            三个候选题，分别包含标题、角度和推荐理由。
        """
        species = brief.get("species", "猫")
        requirements = brief.get("requirements", "")
        if HEALTH_TOPIC.search(requirements):
            candidates = [
                (f"{species}出现不适时，哪些信息值得先记录？", "区分观察记录与疾病诊断", "既提供实用方法，也守住诊疗边界"),
                (f"带{species}就诊前，如何整理一份清楚的病史？", "按时间线梳理症状、饮食和用药", "能帮助运营产出可靠的就医准备指南"),
                (f"{species}健康科普里的适用条件为什么重要？", "解释物种、年龄和个体差异", "适合建立品牌的严谨科普形象"),
            ]
        elif "航空箱" in requirements or "出门" in requirements:
            candidates = [
                (f"第一次带{species}出门，航空箱里该放什么？", "从安全、气味和减负三个角度列清单", "场景具体，便于制作实用的收藏型内容"),
                (f"{species}进入航空箱前，怎样循序渐近地适应？", "拆成熟悉气味、主动探索和短时练习", "步骤清晰，能减少强行装箱带来的应激"),
                (f"带{species}出门时，哪些常见做法看似省心却有风险？", "纠正常见误区并解释替代方案", "反差角度有助于提升阅读与讨论"),
            ]
        else:
            candidates = [
                (f"{species}日常照护中，最值得建立的三个习惯", "把日常照护拆成容易坚持的小步骤", "门槛低，适合新养宠人群收藏"),
                (f"关于{species}的常见误区，哪些细节容易被忽略？", "用生活场景解释原因和替代做法", "兼顾阅读趣味与实用信息"),
                (f"如何判断一件{species}用品是否适合自家情况？", "从物种、年龄和使用场景给出选择框架", "避免绝对化推荐，贴近真实决策"),
            ]
        result = []
        for index, (title, angle, reason) in enumerate(candidates):
            if title in previous_titles:
                title = f"{title}｜新视角 {batch_no}"
            result.append({"client_id": f"candidate-{index + 1}", "title": title, "angle": angle, "reason": reason})
        return result

    async def write_draft(
        self,
        brief: dict[str, Any],
        topic: dict[str, Any],
        feedback: str | None = None,
        parent: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        生成离线示例文章。提供父稿时在原稿基础上补充修改意见。

        Args:
            brief: 创作要求，包含物种、受众、写作要求等信息。
            topic: 本次选中的候选题，包括标题和切入角度。
            feedback: 改稿意见，首次写稿时为空。
            parent: 改稿时使用的父稿及其内容，写初稿时为空。

        Returns:
            标题、正文和主张列表。
        """
        species = brief.get("species", "猫")
        if parent:
            body = parent["body"].rstrip()
            addition = feedback or "补充适用条件、操作步骤与注意事项"
            if "清单" in addition and "出门前的准备清单" not in body:
                body += (
                    "\n\n## 出门前的准备清单\n\n"
                    f"先确认航空箱尺寸适合{species}转身和俯卧，再放入已经熟悉气味的软垫。"
                    "固定好容易移动的用品，携带必要的身份信息和清洁用品。按出行时长准备饮水和食物。"
                    "出发前进行短时适应练习，不要临出门才强行装箱。"
                )
            else:
                body += f"\n\n## 本次修订补充\n\n根据运营意见补充：{addition}。以下内容只提供一般性参考，实际执行仍需结合个体差异。"
            claims = list(parent.get("claims", []))
            claims.append({"id": f"claim-{len(claims) + 1}", "text": addition, "risk": "general", "source_ids": []})
            return {"title": parent["title"], "body": body, "claims": claims}

        body = (
            f"# {topic['title']}\n\n"
            f"## 先理解{species}的感受\n\n"
            f"对{species}来说，陌生空间、晃动和气味变化都可能带来压力。准备的目标不是堆满用品，"
            "而是提供稳定、安全且可以逐渐熟悉的环境。观察它是否愿意主动靠近航空箱，"
            "给它留出自己探索和离开的空间。\n\n"
            "## 让航空箱提前成为熟悉的空间\n\n"
            "在出行前数日把箱门打开，放在相对安静的位置，让宠物按自己的节奏探索。"
            "可以使用熟悉的软垫，并通过短时、可退出的练习建立经验。每次练习都应观察接受程度，"
            "出现明显回避时暂停，而不是用强拉硬塞换取短暂配合。\n\n"
            "## 途中观察与到达后的安排\n\n"
            "途中保持箱体稳定，避免频繁开箱。到达后先提供安静空间，再逐步恢复饮食和活动。"
            "把熟悉的软垫放在休息区，让它自己决定什么时候出来探索。"
        )
        claims = [
            {"id": "claim-1", "text": "可以使用熟悉的软垫，并通过短时、可退出的练习建立经验。", "risk": "general", "source_ids": []},
            {"id": "claim-2", "text": "途中保持箱体稳定，避免频繁开箱。", "risk": "general", "source_ids": []},
        ]
        # 本地模板只在实际讨论免疫方案时加入接种建议。
        subject = f"{topic['title']}\n{brief.get('requirements', '')}"
        if re.search(r"(?:疫苗|接种)(?:种类|方案|间隔|时间|频率)|(?:打|接种)疫苗", subject):
            advice = "疫苗种类和接种间隔应由兽医根据个体暴露风险和健康状况评估后决定"
            body += (
                f"\n\n## 免疫方案与就医边界\n\n{advice}。"
                "本文仅用于宠物健康科普，不能替代专业兽医诊疗；如出现持续或加重的不适，请及时就医。"
            )
            claims.append(
                {
                    "id": "claim-3",
                    "text": advice,
                    "risk": "medical",
                    "source_ids": [],
                    "scope": species,
                }
            )
        return {"title": topic["title"], "body": body, "claims": claims}
