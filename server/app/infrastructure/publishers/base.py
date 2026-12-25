"""
渠道发布器。

测试模式在进程内模拟受理和回执。正式模式对接微信公众号草稿、提交和查询接口。
小红书正式发布目前通过手动导出完成。
"""

from typing import Any, Protocol

import httpx

from app.config import Settings
from app.core.errors import DomainError


class Publisher(Protocol):
    provider: str
    async def submit(self, channel: str, publication: dict[str, Any], content: dict[str, Any]) -> dict[str, Any]:
        """向平台提交内容并返回平台回执。"""
        ...
    async def receipt(self, channel: str, publication: dict[str, Any]) -> dict[str, Any]:
        """查询平台当前的处理结果。"""
        ...


class TestPublisher:
    """在当前进程内模拟平台受理和回执，无需网络请求。"""

    provider = "test"

    def __init__(self) -> None:
        """
        准备提交记录和可模拟失败或未知结果的渠道集合。
        """
        self.fail_channels: set[str] = set()
        self.unknown_channels: set[str] = set()
        self.submissions: list[str] = []

    async def submit(self, channel: str, publication: dict[str, Any], content: dict[str, Any]) -> dict[str, Any]:
        """向平台提交内容并返回平台回执。"""
        self.submissions.append(publication["id"])
        if channel in self.fail_channels:
            raise DomainError("platform_rejected", f"测试平台拒绝 {channel} 内容", status_code=502)
        return {"platform_task_id": f"test_{publication['id']}", "status": "processing", "receipt": {"accepted": True, "provider": "test"}}

    async def receipt(self, channel: str, publication: dict[str, Any]) -> dict[str, Any]:
        """查询平台当前的处理结果。"""
        task_id = publication.get("platform_task_id") or f"test_{publication['id']}"
        if channel in self.unknown_channels:
            return {"status": "result_unknown", "platform_task_id": task_id, "receipt": {"message": "测试回执暂不可核实"}}
        return {
            "status": "succeeded",
            "platform_task_id": task_id,
            "receipt": {"provider": "test", "url": f"https://test.invalid/{channel}/{task_id}", "verified": True},
        }


class ConfiguredOfficialPublisher:
    provider = "official"

    def __init__(self, settings: Settings) -> None:
        """
        保存账号配置并创建平台 HTTP 客户端。

        Args:
            settings: 服务配置。
        """
        self.settings = settings
        self.client = httpx.AsyncClient(timeout=30)

    def _account(self, channel: str, publication: dict[str, Any]):
        """
        校验公众号账号、访问令牌和封面素材。

        Args:
            channel: 渠道标识，xhs 表示小红书，wechat 表示公众号。
            publication: 渠道发布记录，包含平台任务号和当前状态。

        Returns:
            与目标账号编号匹配的公众号配置。
        """
        if channel != "wechat":
            raise DomainError("platform_permission_denied", "当前没有经核实的小红书发布权限，请使用手动导出", status_code=422)
        account = self.settings.wechat_accounts.get(publication["target_account_id"])
        if not account or not account.access_token or not account.thumb_media_id:
            raise DomainError("platform_authorization_missing", "公众号目标账号缺少令牌或封面素材，请使用手动导出", status_code=422)
        return account

    async def _post(self, endpoint: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
        """
        向微信公众号发送请求，处理平台错误码。

        Args:
            endpoint: 微信接口的相对路径。
            token: 目标公众号的访问令牌。
            payload: 本次操作提交的字段。

        Returns:
            平台返回的 JSON 数据。
        """
        try:
            response = await self.client.post(
                f"https://api.weixin.qq.com/cgi-bin/{endpoint}",
                params={"access_token": token},
                json=payload,
            )
            response.raise_for_status()
        except httpx.HTTPError:
            # 请求地址含账号凭据，任务错误只保存脱敏后的说明。
            raise RuntimeError("微信请求失败，平台受理状态待核实") from None
        data = response.json()
        code = data.get("errcode", 0)
        if code in {40001, 40014, 42001, 48001, 40164}:
            raise DomainError("platform_permission_denied", f"微信授权检查失败（{code}），可手动导出", status_code=422)
        if code:
            raise DomainError("platform_rejected", f"微信拒绝请求（{code}）", status_code=502)
        return data

    async def submit(self, channel: str, publication: dict[str, Any], content: dict[str, Any]) -> dict[str, Any]:
        """
        先创建公众号草稿，再用草稿编号提交发布。

        Args:
            channel: 渠道标识，xhs 表示小红书，wechat 表示公众号。
            publication: 渠道发布记录，包含平台任务号和当前状态。
            content: 目标渠道的完整成品数据。

        Returns:
            平台发布编号、处理中状态和原始回执。缺少编号时交由发布服务标记为待核实。
        """
        account = self._account(channel, publication)
        article = {"title": content["title"], "content": content["article_html"], "thumb_media_id": account.thumb_media_id}
        token = account.access_token.get_secret_value()
        draft = await self._post("draft/add", token, {"articles": [article]})
        if not draft.get("media_id"):
            raise DomainError("draft_creation_failed", "微信未返回草稿编号，尚未提交发布", status_code=502)
        submitted = await self._post("freepublish/submit", token, {"media_id": draft["media_id"]})
        return {"platform_task_id": submitted.get("publish_id"), "status": "processing", "receipt": submitted}

    async def receipt(self, channel: str, publication: dict[str, Any]) -> dict[str, Any]:
        """
        按发布编号查询公众号处理状态。

        Args:
            channel: 渠道标识，xhs 表示小红书，wechat 表示公众号。
            publication: 渠道发布记录，包含平台任务号和当前状态。

        Returns:
            归一化后的发布状态和回执。没有编号时返回待核实。
        """
        account = self._account(channel, publication)
        task_id = publication.get("platform_task_id")
        if not task_id:
            return {"status": "result_unknown", "receipt": {"message": "微信未返回发布编号，请在公众号后台核实"}}
        data = await self._post("freepublish/get", account.access_token.get_secret_value(), {"publish_id": task_id})
        status = {0: "succeeded", 1: "processing", 2: "failed", 3: "failed", 4: "failed", 5: "failed", 6: "failed"}.get(data.get("publish_status"), "result_unknown")
        return {"status": status, "platform_task_id": task_id, "receipt": data}

    async def close(self) -> None:
        """关闭连接池或外部客户端并释放资源。"""
        await self.client.aclose()


def build_publisher(settings: Settings) -> Publisher:
    """
    根据发布模式创建对应的适配器。

    Args:
        settings: 服务配置。

    Returns:
        进程内测试发布器或正式公众号发布器。
    """
    if settings.publisher_provider == "test":
        return TestPublisher()
    if settings.publisher_provider == "official":
        return ConfiguredOfficialPublisher(settings)
    raise ValueError("PUBLISHER_PROVIDER must be 'test' or 'official'")
