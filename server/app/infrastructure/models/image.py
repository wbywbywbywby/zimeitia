"""阿里云百炼生图适配器，支持 OpenAI 兼容协议和 DashScope 原生协议。"""

import io
import re

import httpx
from PIL import Image, ImageOps

from app.config import Settings
from app.core.usage import record_usage


def _response_ids(response: httpx.Response, data=None) -> tuple[str | None, str | None]:
    """提取百炼原生或兼容响应的错误码与请求 ID，避免记录原始报文和签名链接。"""
    if data is None:
        try:
            data = response.json()
        except (ValueError, httpx.ResponseNotRead):
            data = {}
    if not isinstance(data, dict):
        data = {}
    error = data.get("error")
    if not isinstance(error, dict):
        error = {}
    code = data.get("code") or error.get("code")
    request_id = (
        data.get("request_id") or error.get("request_id") or response.headers.get("x-request-id")
        or response.headers.get("x-dashscope-request-id") or response.headers.get("x-oss-request-id")
    )

    def identifier(value):
        if isinstance(value, (str, int)) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", str(value)):
            return str(value)
        return None

    return identifier(code), identifier(request_id)


class QwenImage:
    """每次生成一张插画，立即下载临时链接中的图片供本地排版。"""

    def __init__(self, settings: Settings):
        self.model = settings.image_model
        base = settings.image_base_url.rstrip("/")
        self.native = settings.image_api_style == "dashscope" or (
            settings.image_api_style == "auto" and self.model.lower().startswith("wan")
        )
        self.parameters = {"n": 1, "size": "1152x1536", "watermark": False}
        if self.native:
            base = base.removesuffix("/compatible-mode/v1").removesuffix("/api/v1")
            self.endpoint = f"{base}/api/v1/services/aigc/multimodal-generation/generation"
            self.parameters["size"] = self.parameters["size"].replace("x", "*")
        else:
            self.endpoint = f"{base}/images/generations"
            self.parameters.update(response_format="url", prompt_extend=False)
        self.api_key = settings.dashscope_api_key
        self.client = httpx.AsyncClient(timeout=settings.image_timeout_seconds)

    def _payload(self, prompt: str) -> dict:
        if self.native:
            return {
                "model": self.model,
                "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
                "parameters": self.parameters,
            }
        return {"model": self.model, "prompt": prompt, **self.parameters}

    async def generate(self, prompt: str) -> Image.Image:
        """
        请求插画并解码为 RGB 图片。

        Args:
            prompt: 当前卡片的物种、主题和场景描述。

        Returns:
            已加载到内存的图片，供 Pillow 排版。

        Raises:
            ValueError: 生图或下载失败，提示失败阶段及可用的错误码和请求 ID。
        """
        stage = "生图"
        generation_id = None
        try:
            response = await self.client.post(
                self.endpoint,
                headers={"Authorization": f"Bearer {self.api_key.get_secret_value().strip()}"},
                json=self._payload(prompt),
            )
            response.raise_for_status()
            data = response.json()
            record_usage(data)
            if self.native:
                parts = data["output"]["choices"][0]["message"]["content"]
                url = httpx.URL(next(part["image"] for part in parts if "image" in part))
            else:
                url = httpx.URL(data["data"][0]["url"])
            if url.scheme != "https" or not url.host or url.userinfo:
                raise ValueError("链接无效")

            _, generation_id = _response_ids(response, data)
            stage = "图片下载"
            # 下载地址由图片服务提供。仅生成请求携带密钥，临时链接也不写入素材记录。
            async with self.client.stream("GET", url, timeout=30.0) as download:
                if not download.is_success:
                    # 流式响应关闭前读取错误信息，成功的图片仍按原有大小限制分块下载。
                    await download.aread()
                download.raise_for_status()
                buffer = io.BytesIO()
                async for chunk in download.aiter_bytes():
                    buffer.write(chunk)
                    if buffer.tell() > 20 * 1024 * 1024:
                        raise ValueError("图片过大")
            buffer.seek(0)
            with Image.open(buffer) as image:
                return ImageOps.exif_transpose(image).convert("RGB")
        except httpx.TimeoutException:
            raise ValueError(f"{stage}超时，请重试") from None
        except httpx.HTTPStatusError as exc:
            code, request_id = _response_ids(exc.response)
            details = [f"HTTP {exc.response.status_code}"]
            if code:
                details.append(f"错误码 {code}")
            if request_id:
                details.append(f"请求 ID {request_id}")
            if generation_id and generation_id != request_id:
                details.append(f"生图请求 ID {generation_id}")
            raise ValueError(f"{stage}请求失败（{'，'.join(details)}）") from None
        except (httpx.HTTPError, httpx.InvalidURL, KeyError, IndexError, StopIteration, TypeError, ValueError,
                OSError, Image.DecompressionBombError):
            raise ValueError(f"{stage}失败，连接异常或返回内容无效") from None
