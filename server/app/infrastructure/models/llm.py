"""文本模型接口和 OpenAI 兼容 API 适配器。"""

import json
from time import monotonic
from typing import Any, Protocol

import httpx

from app.config import Settings
from app.core import prompts
from app.core.errors import DomainError
from app.core.usage import record_usage, stream_preview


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


def _has_text(item: Any, *fields: str) -> bool:
    """检查模型生成的必填文字字段，避免空值进入数据库或工作流。"""
    return isinstance(item, dict) and all(isinstance(item.get(field), str) and item[field].strip() for field in fields)


def _choice(data: dict) -> dict:
    choice = data["choices"][0]
    if choice.get("finish_reason") == "length":
        raise DomainError("llm_truncated", "文字模型输出超出长度限制，请缩短创作要求", status_code=502)
    return choice


class OpenAICompatibleLLM:
    def __init__(self, settings: Settings) -> None:
        """
        检查模型凭据并建立异步 HTTP 客户端。

        Args:
            settings: 服务配置。
        """
        self.base_url = settings.llm_base_url.rstrip("/")
        self.api_key = settings.llm_api_key.get_secret_value().strip() if settings.llm_api_key else ""
        if not self.api_key:
            raise ValueError("请在 server/.env 中填写 LLM_API_KEY")
        self.deepseek = self.base_url in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
        self.model = settings.llm_model
        self.source = "deepseek" if self.deepseek else self.model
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
                text += _choice(chunk)["delta"].get("content") or ""
                if preview and text and monotonic() >= next_update:
                    await preview(text)
                    next_update = monotonic() + 0.3
            record_usage({"usage": usage})
            return text
        finally:
            if preview and next_update:
                await preview("")

    async def generate_json(self, task: str, payload: dict[str, Any]) -> dict[str, Any]:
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
                    text = _choice(data)["message"]["content"]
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
        data = await self.generate_json(prompts.GENERATE_TOPICS, {"brief": brief, "previous_titles": previous_titles, "batch_no": batch_no})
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
        data = await self.generate_json(prompts.WRITE_DRAFT, {"brief": brief, "topic": topic, "feedback": feedback, "parent": previous})
        claims = data.get("claims")
        if not _has_text(data, "title", "body") or not isinstance(claims, list) or not all(
            _has_text(item, "id", "text", "risk") for item in claims
        ):
            raise DomainError("llm_invalid_draft", "文字模型返回的稿件缺少标题、正文或主张字段", status_code=502)
        return {"title": data["title"], "body": data["body"], "claims": claims}
