import json

import httpx

from app.config import Settings
from app.infrastructure.publishers.base import ConfiguredOfficialPublisher


async def test_wechat_draft_submit_and_receipt_without_network():
    settings = Settings(wechat_accounts={"wx": {"access_token": "unit", "thumb_media_id": "cover"}})
    adapter = ConfiguredOfficialPublisher(settings)
    await adapter.client.aclose()
    calls = []

    def respond(request):
        calls.append(request.url.path)
        assert request.url.host == "api.weixin.qq.com"
        assert request.url.params["access_token"] == "unit"
        body = json.loads(request.content)
        if request.url.path.endswith("/draft/add"):
            assert body["articles"] == [{"title": "标题", "content": "<p>全文</p>", "thumb_media_id": "cover"}]
            return httpx.Response(200, json={"media_id": "draft1"})
        if request.url.path.endswith("/freepublish/submit"):
            assert body == {"media_id": "draft1"}
            return httpx.Response(200, json={"publish_id": "pub1"})
        assert body == {"publish_id": "pub1"}
        return httpx.Response(200, json={"publish_status": 0})

    adapter.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    pub = {"id": "local", "target_account_id": "wx"}
    try:
        assert (await adapter.receipt("wechat", pub))["status"] == "result_unknown"
        submit = await adapter.submit("wechat", pub, {"title": "标题", "article_html": "<p>全文</p>"})
        pub["platform_task_id"] = submit["platform_task_id"]
        assert (await adapter.receipt("wechat", pub))["status"] == "succeeded"
        assert calls == ["/cgi-bin/draft/add", "/cgi-bin/freepublish/submit", "/cgi-bin/freepublish/get"]
    finally:
        await adapter.close()
