from dataclasses import dataclass
from secrets import compare_digest
from typing import Annotated

from fastapi import Header, Request

from app.bootstrap import Runtime
from app.core.errors import DomainError
from app.core.services.container import Services


@dataclass
class Operator:
    """当前请求操作者的身份和可访问品牌范围。"""
    id: str
    role: str
    brand_ids: list[str] | None = None


def get_runtime(request: Request) -> Runtime:
    """从应用状态中取出运行时对象。"""
    return request.app.state.runtime


def get_services(request: Request) -> Services:
    """取出本次请求要用的业务服务集合。"""
    return request.app.state.runtime.services


async def current_operator(
    request: Request,
    x_operator_id: Annotated[str | None, Header(description="个人密钥对应的操作人编号")] = None,
    x_api_key: Annotated[str | None, Header()] = None,
) -> Operator:
    """验证请求密钥，并确定操作者身份和角色。"""
    settings = request.app.state.runtime.settings
    key = (x_api_key or "").encode()
    if settings.operator_keys:
        account = settings.operator_keys.get(x_operator_id or "")
        if not account or not key or not compare_digest(key, account.key.get_secret_value().encode()):
            raise DomainError("unauthorized", "操作人或个人密钥无效", status_code=401)
        operator = Operator(x_operator_id, account.role, account.brand_ids)
    elif settings.api_key:
        if not compare_digest(key, settings.api_key.encode()):
            raise DomainError("unauthorized", "API Key 无效", status_code=401)
        operator = Operator("service-account", "operator")
    elif settings.publisher_provider == "test" and request.client and request.client.host in {"127.0.0.1", "::1"}:
        operator = Operator("local-development", "admin")
    else:
        raise DomainError("unauthorized", "请配置操作人凭据", status_code=401)

    if operator.brand_ids is not None:
        queries = {
            "project_id": "SELECT brand_id FROM projects WHERE id = %s",
            "release_id": "SELECT p.brand_id FROM releases r JOIN projects p ON p.id = r.project_id WHERE r.id = %s",
            "publication_id": "SELECT p.brand_id FROM publications r JOIN projects p ON p.id = r.project_id WHERE r.id = %s",
            "asset_id": "SELECT p.brand_id FROM assets a JOIN projects p ON p.id = a.project_id WHERE a.id = %s",
            "job_id": "SELECT p.brand_id FROM jobs j JOIN projects p ON p.id = j.project_id WHERE j.id = %s",
        }
        for name, query in queries.items():
            if name in request.path_params:
                row = await request.app.state.runtime.db.fetch_one(query, (request.path_params[name],))
                if not row or row["brand_id"] not in operator.brand_ids:
                    raise DomainError("forbidden", "无权访问该品牌资源", status_code=403)
    return operator


def check_verified_sources(operator: Operator, sources) -> None:
    """检查当前品牌是否已有可供核验的兽医资料。"""
    if operator.role == "operator" and any(source.verified for source in sources):
        raise DomainError("forbidden", "核验资料需要 veterinary 或 admin 权限", status_code=403)
"""为 API 请求准备业务服务，并校验操作者身份与品牌权限。"""

