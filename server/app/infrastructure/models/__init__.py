from app.config import Settings

from .llm import LLM, OpenAICompatibleLLM
from .local import LocalLLM

__all__ = ["LLM", "LocalLLM", "OpenAICompatibleLLM", "build_llm"]


def build_llm(settings: Settings) -> LocalLLM | OpenAICompatibleLLM:
    """按配置选择文字模型。密钥留空时，自动模式继续使用本地模板。"""
    if settings.use_local_llm:
        return LocalLLM()
    return OpenAICompatibleLLM(settings)

