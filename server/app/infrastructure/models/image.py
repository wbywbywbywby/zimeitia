"""阿里云百炼生图适配器，支持 OpenAI 兼容协议和 DashScope 原生协议。"""

import io

import httpx
from PIL import Image, ImageOps

from app.config import Settings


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
            ValueError: 接口失败、图片链接无效或图片无法解码。
        """
        try:
            response = await self.client.post(
                self.endpoint,
                headers={"Authorization": f"Bearer {self.api_key.get_secret_value().strip()}"},
                json=self._payload(prompt),
            )
            response.raise_for_status()
            data = response.json()
            if self.native:
                parts = data["output"]["choices"][0]["message"]["content"]
                url = httpx.URL(next(part["image"] for part in parts if "image" in part))
            else:
                url = httpx.URL(data["data"][0]["url"])
            if url.scheme != "https" or not url.host or url.userinfo:
                raise ValueError("链接无效")

            # 下载地址由图片服务提供。仅生成请求携带密钥，临时链接也不写入素材记录。
            async with self.client.stream("GET", url, timeout=30.0) as download:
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
            raise ValueError("图片生成或下载超时，请重试") from None
        except httpx.HTTPStatusError as exc:
            raise ValueError(f"图片服务请求失败（HTTP {exc.response.status_code}）") from None
        except (httpx.HTTPError, httpx.InvalidURL, KeyError, IndexError, StopIteration, TypeError, ValueError,
                OSError, Image.DecompressionBombError):
            raise ValueError("图片服务连接失败或返回的图片无效") from None
