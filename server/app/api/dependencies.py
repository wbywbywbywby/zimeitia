"""
FastAPI 请求依赖。

校验单一 API Key，为接口提供固定的审计标识和业务服务。
"""

from secrets import compare_digest
from typing import Annotated

from fastapi import Header, Request

from app.bootstrap import Runtime
from app.core.errors import DomainError
from app.core.services.container import Services


def get_runtime(request: Request) -> Runtime:
    """从应用状态中取出运行时对象。"""
    return request.app.state.runtime


def get_services(request: Request) -> Services:
    """取出本次请求要用的业务服务集合。"""
    return request.app.state.runtime.services


async def current_operator(
    request: Request,
    x_api_key: Annotated[str | None, Header(description="服务端配置的 API Key")] = None,
) -> str:
    """
    校验请求的 API Key。

    仅在未配置密钥、使用测试发布器且请求来自本机回环地址时允许免密访问。

    Args:
        request: 当前 FastAPI 请求。
        x_api_key: X-API-Key 请求头中的密钥。

    Returns:
        审计记录使用的固定操作人标识 local-operator。鉴权失败时返回 HTTP 401。
    """
    settings = request.app.state.runtime.settings
    if settings.api_key:
        if not compare_digest((x_api_key or "").encode(), settings.api_key.encode()):
            raise DomainError("unauthorized", "API Key 无效", status_code=401)
    elif not (settings.publisher_provider == "test" and request.client and request.client.host in {"127.0.0.1", "::1"}):
        raise DomainError("unauthorized", "请配置 API Key", status_code=401)
    return "local-operator"
