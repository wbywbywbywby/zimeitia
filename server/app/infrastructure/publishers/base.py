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
    """In-process platform simulator. It never performs network requests."""

    provider = "test"

    def __init__(self) -> None:
        """执行“__init__”这一步业务逻辑。"""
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
        """执行“__init__”这一步业务逻辑。"""
        self.settings = settings
        self.client = httpx.AsyncClient(timeout=30)

    def _account(self, channel: str, publication: dict[str, Any]):
        """检查并读取目标平台账号配置。"""
        if channel != "wechat":
            raise DomainError("platform_permission_denied", "当前没有经核实的小红书发布权限，请使用手动导出", status_code=422)
        account = self.settings.wechat_accounts.get(publication["target_account_id"])
        if not account or not account.access_token or not account.thumb_media_id:
            raise DomainError("platform_authorization_missing", "公众号目标账号缺少令牌或封面素材，请使用手动导出", status_code=422)
        return account

    async def _post(self, endpoint: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
        """向平台发送一次 HTTP 请求并处理错误。"""
        try:
            response = await self.client.post(
                f"https://api.weixin.qq.com/cgi-bin/{endpoint}",
                params={"access_token": token},
                json=payload,
            )
            response.raise_for_status()
        except httpx.HTTPError:
            # The request URL contains the account credential. Never persist it in a job error.
            raise RuntimeError("微信请求失败，平台受理状态待核实") from None
        data = response.json()
        code = data.get("errcode", 0)
        if code in {40001, 40014, 42001, 48001, 40164}:
            raise DomainError("platform_permission_denied", f"微信授权检查失败（{code}），可手动导出", status_code=422)
        if code:
            raise DomainError("platform_rejected", f"微信拒绝请求（{code}）", status_code=502)
        return data

    async def submit(self, channel: str, publication: dict[str, Any], content: dict[str, Any]) -> dict[str, Any]:
        """向平台提交内容并返回平台回执。"""
        account = self._account(channel, publication)
        article = {"title": content["title"], "content": content["article_html"], "thumb_media_id": account.thumb_media_id}
        token = account.access_token.get_secret_value()
        draft = await self._post("draft/add", token, {"articles": [article]})
        if not draft.get("media_id"):
            raise DomainError("draft_creation_failed", "微信未返回草稿编号，尚未提交发布", status_code=502)
        submitted = await self._post("freepublish/submit", token, {"media_id": draft["media_id"]})
        return {"platform_task_id": submitted.get("publish_id"), "status": "processing", "receipt": submitted}

    async def receipt(self, channel: str, publication: dict[str, Any]) -> dict[str, Any]:
        """查询平台当前的处理结果。"""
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
    """根据配置选择实际使用的发布器。"""
    if settings.publisher_provider == "test":
        return TestPublisher()
    if settings.publisher_provider == "official":
        return ConfiguredOfficialPublisher(settings)
    raise ValueError("PUBLISHER_PROVIDER must be 'test' or 'official'")

"""定义发布器接口，并提供不会向真实平台发内容的测试实现。"""

