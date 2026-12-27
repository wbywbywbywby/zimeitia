"""
文本模型接口与两种实现。

LocalLLM 用固定文案和模板完成离线演示。OpenAICompatibleLLM 使用核心模块 prompts.py 中的提示词，
向外部模型提交 JSON 请求。两者都提供选题、写稿和小红书卡片规划。
"""

import json
import re
from time import monotonic
from typing import Any, Protocol

import httpx

from app.config import Settings
from app.core import prompts
from app.core.clinical import HEALTH_TOPIC, strip_generic_advice
from app.core.errors import DomainError
from app.core.usage import record_usage, stream_preview


def compact_summary(text: str, limit: int = 108) -> str:
    """
    尽量按完整句子或分句提取摘要。

    Args:
        text: 待处理的文本。
        limit: 摘要允许的最大字符数。

    Returns:
        受长度限制的摘要，无法提取时返回阅读全文的提示。
    """

    plain = re.sub(r"[#>*`\[\]]", "", text).strip()
    clauses = [part.strip() for part in re.split(r"(?<=[。！？；\n])", plain) if part.strip()]
    selected: list[str] = []
    length = 0
    for clause in clauses:
        if len(clause) > limit:
            subclauses = [p.strip() for p in re.split(r"(?<=[，、：])", clause) if p.strip()]
        else:
            subclauses = [clause]
        for part in subclauses:
            if len(part) > limit:
                continue
            if length + len(part) > limit:
                return "".join(selected) or "查看已审全文，了解完整步骤、适用条件和注意事项。"
            selected.append(part)
            length += len(part)
    return "".join(selected) or "查看已审全文，了解完整步骤、适用条件和注意事项。"


class LLM(Protocol):
    async def generate_topics(
        self, brief: dict[str, Any], previous_titles: list[str], batch_no: int
    ) -> list[dict[str, str]]:
        """根据项目简介生成候选选题。"""
        ...

    async def write_draft(
        self,
        brief: dict[str, Any],
        topic: dict[str, Any],
        feedback: str | None = None,
        parent: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """根据选题和资料生成稿件。"""
        ...

    async def plan_xhs(
        self, brief: dict[str, Any], manuscript: dict[str, Any]
    ) -> dict[str, Any]:
        """规划小红书图文成品。"""
        ...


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

    async def plan_xhs(
        self, brief: dict[str, Any], manuscript: dict[str, Any]
    ) -> dict[str, Any]:
        """
        根据正文标题和段落规划封面、摘要卡与配套文案。

        Args:
            brief: 创作要求，包含物种、受众、写作要求等信息。
            manuscript: 当前稿件，包含标题、正文和主张。

        Returns:
            标题、短文、标签及按页排列的卡片。
        """
        # 渠道服务依赖文本模型接口，延迟导入避免模块初始化时的循环依赖。
        from app.core.channels.xiaohongshu.planning import local_plan

        return local_plan(brief, manuscript)


def _has_text(item: Any, *fields: str) -> bool:
    """检查模型生成的必填文字字段，避免空值进入数据库或工作流。"""
    return isinstance(item, dict) and all(isinstance(item.get(field), str) and item[field].strip() for field in fields)


class OpenAICompatibleLLM:
    def __init__(self, settings: Settings) -> None:
        """
        检查模型凭据并建立异步 HTTP 客户端。

        Args:
            settings: 服务配置。
        """
        if not settings.llm_api_key:
            raise ValueError("请在 server/.env 中填写 LLM_API_KEY")
        self.base_url = settings.llm_base_url.rstrip("/")
        self.api_key = settings.llm_api_key.get_secret_value().strip()
        if not self.api_key:
            raise ValueError("请在 server/.env 中填写 LLM_API_KEY")
        self.deepseek = self.base_url in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
        self.model = settings.llm_model
        self.client = httpx.AsyncClient(timeout=90)

    async def close(self) -> None:
        """关闭连接池或外部客户端并释放资源。"""
        await self.client.aclose()

    async def _read_stream(self, response: httpx.Response) -> str:
        """只展示正文增量，完整 JSON 留给原有校验逻辑。"""
        preview = stream_preview.get()
        text = ""
        usage = None
        next_update = 0
        try:
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = line[5:].strip()
                if event == "[DONE]":
                    break
                chunk = json.loads(event)
                if chunk.get("usage"):
                    usage = chunk["usage"]
                if not chunk.get("choices"):
                    continue
                choice = chunk["choices"][0]
                if choice.get("finish_reason") == "length":
                    raise DomainError("llm_truncated", "文字模型输出超出长度限制，请缩短创作要求", status_code=502)
                text += choice["delta"].get("content") or ""
                if preview and text and monotonic() >= next_update:
                    await preview(text)
                    next_update = monotonic() + 0.3
            record_usage({"usage": usage})
            return text
        finally:
            if preview and next_update:
                await preview("")

    async def _generate_json(self, task: str, payload: dict[str, Any]) -> Any:
        """
        把通用编辑规则、任务要求和输入发送给模型，解析响应中的 JSON。

        Args:
            task: 当前任务的提示词。
            payload: 发送给模型的业务输入。

        Returns:
            模型生成的结构化结果，由具体任务方法读取所需字段。
        """
        fields = ("brand_config_version", "species", "pet_appearance", "audience", "requirements", "tone", "references")
        brief = payload["brief"]
        payload = {**payload, "brief": {key: brief[key] for key in fields if key in brief}}
        request = {
            "model": self.model,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0 if self.deepseek else 0.4,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": prompts.EDITOR_SYSTEM},
                {"role": "user", "content": json.dumps({"task": task, "input": payload}, ensure_ascii=False, default=str)},
            ],
        }
        if self.deepseek:
            # DeepSeek 默认开启思考模式，关闭后 temperature 才会生效。
            request["thinking"] = {"type": "disabled"}
            request["max_tokens"] = 8192
        try:
            async with self.client.stream(
                "POST", f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=request,
            ) as response:
                response.raise_for_status()
                if "application/json" in response.headers.get("content-type", ""):
                    # 兼容忽略 stream 参数的接口。
                    await response.aread()
                    data = response.json()
                    record_usage(data)
                    choice = data["choices"][0]
                    if choice.get("finish_reason") == "length":
                        raise DomainError("llm_truncated", "文字模型输出超出长度限制，请缩短创作要求", status_code=502)
                    text = choice["message"]["content"]
                else:
                    text = await self._read_stream(response)
            result = json.loads(text)
            if not isinstance(result, dict):
                raise ValueError("expected JSON object")
            return result
        except httpx.TimeoutException:
            raise DomainError("llm_timeout", "文字模型请求超时，请稍后重试", status_code=504) from None
        except httpx.HTTPStatusError as exc:
            # 错误信息会写入任务记录，只保留状态码和可操作的说明。
            message = {
                401: "请检查 LLM_API_KEY",
                402: "请检查模型账户余额",
                403: "请检查模型访问权限",
                429: "请求过于频繁，请稍后重试",
            }.get(exc.response.status_code, "请检查模型名称和接口配置")
            raise DomainError("llm_api_error", f"文字模型返回 HTTP {exc.response.status_code}，{message}", status_code=502) from None
        except httpx.HTTPError:
            raise DomainError("llm_unreachable", "无法连接文字模型接口，请检查网络和接口地址", status_code=502) from None
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            raise DomainError("llm_invalid_response", "文字模型未返回有效的 JSON 内容", status_code=502) from None

    async def generate_topics(self, brief: dict[str, Any], previous_titles: list[str], batch_no: int) -> list[dict[str, str]]:
        """
        调用选题提示词，传入历史标题与当前批次。

        Args:
            brief: 创作要求，包含物种、受众、写作要求等信息。
            previous_titles: 同一品牌历次生成过的标题。
            batch_no: 当前项目的候选批次序号。

        Returns:
            模型生成的候选题列表。
        """
        data = await self._generate_json(prompts.GENERATE_TOPICS, {"brief": brief, "previous_titles": previous_titles, "batch_no": batch_no})
        topics = data.get("topics")
        if not isinstance(topics, list) or len(topics) < 2 or not all(
            _has_text(item, "title", "angle", "reason") for item in topics
        ):
            raise DomainError("llm_invalid_topics", "文字模型返回的候选选题不完整", status_code=502)
        return topics

    async def write_draft(self, brief: dict[str, Any], topic: dict[str, Any], feedback: str | None = None, parent: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        调用长文提示词。改稿时同时传入旧稿和意见。

        Args:
            brief: 创作要求，包含物种、受众、写作要求等信息。
            topic: 本次选中的候选题，包括标题和切入角度。
            feedback: 改稿意见，首次写稿时为空。
            parent: 改稿时使用的父稿及其内容，写初稿时为空。

        Returns:
            模型返回的标题、正文和主张数据。
        """
        # 改稿只发送内容和主张，内部版本状态及核查记录留在本地。
        previous = {k: parent[k] for k in ("title", "body", "claims")} if parent else None
        data = await self._generate_json(prompts.WRITE_DRAFT, {"brief": brief, "topic": topic, "feedback": feedback, "parent": previous})
        claims = data.get("claims")
        if not _has_text(data, "title", "body") or not isinstance(claims, list) or not all(
            _has_text(item, "id", "text", "risk") for item in claims
        ):
            raise DomainError("llm_invalid_draft", "文字模型返回的稿件缺少标题、正文或主张字段", status_code=502)
        return {"title": data["title"], "body": data["body"], "claims": claims}

    async def plan_xhs(self, brief: dict[str, Any], manuscript: dict[str, Any]) -> dict[str, Any]:
        """
        调用小红书提示词，为已审正文规划图文内容。

        Args:
            brief: 创作要求，包含物种、受众、写作要求等信息。
            manuscript: 当前稿件，包含标题、正文和主张。

        Returns:
            包含卡片、文案和标签的模型响应。
        """
        from app.core.channels.xiaohongshu.planning import plan_failure_reasons, validate_plan

        def normalize(plan: Any) -> dict[str, Any]:
            if not isinstance(plan, dict):
                return {}
            plan.setdefault("title", "")
            plan.setdefault("caption", "")
            plan.setdefault("tags", [])
            if not isinstance(plan.get("cards"), list):
                plan["cards"] = []
            from app.core.channels.xiaohongshu.planning import needs_health_notice

            if not needs_health_notice(manuscript, brief):
                for item in [plan, *plan["cards"]]:
                    if isinstance(item, dict):
                        for field in ("title", "caption", "text"):
                            if isinstance(item.get(field), str):
                                item[field] = strip_generic_advice(item[field])
            return plan

        source = "deepseek" if self.deepseek else self.model
        plan = normalize(await self._generate_json(prompts.PLAN_XHS, {"brief": brief, "manuscript": manuscript}))
        reasons = plan_failure_reasons(plan, manuscript, brief)
        if not reasons:
            return {**plan, "planning_source": source}

        repair_task = (
            prompts.PLAN_XHS + " 上一版未通过校验，请只修复指定问题并返回完整的新 JSON 计划。"
            "不能更改已审稿件事实，source_excerpt 必须继续逐字摘自正文。"
        )
        repaired = normalize(await self._generate_json(repair_task, {
            "brief": brief,
            "manuscript": manuscript,
            "invalid_plan": plan,
            "failed_pages": sorted(reasons),
            "failure_reasons": {str(page): errors for page, errors in reasons.items()},
        }))
        if not validate_plan(repaired, manuscript, brief):
            return {**repaired, "planning_source": f"{source}_repaired"}

        fallback = await LocalLLM().plan_xhs(brief, manuscript)
        return {**fallback, "planning_source": "local_fallback"}


def build_llm(settings: Settings) -> LocalLLM | OpenAICompatibleLLM:
    """按配置选择文字模型。密钥留空时，自动模式继续使用本地模板。"""
    if settings.use_local_llm:
        return LocalLLM()
    return OpenAICompatibleLLM(settings)
