"""通过 HTTP 检查单密钥鉴权与本机测试模式的免密条件。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.config import Settings
from app.main import app


@pytest.mark.parametrize(("key", "header", "provider", "host", "expected"), [
    ("test-key", "test-key", "official", "192.0.2.1", 200),
    ("test-key", "wrong", "test", "127.0.0.1", 401),
    ("test-key", None, "test", "127.0.0.1", 401),
    (None, None, "test", "127.0.0.1", 200),
    ("", None, "test", "::1", 200),
    (None, None, "test", "192.0.2.1", 401),
    (None, None, "official", "127.0.0.1", 401),
])
async def test_api_key_auth(monkeypatch, key, header, provider, host, expected):
    settings = Settings(_env_file=None, API_KEY=key, PUBLISHER_PROVIDER=provider)
    projects = SimpleNamespace(list_brands=AsyncMock(return_value=[]))
    runtime = SimpleNamespace(settings=settings, services=SimpleNamespace(projects=projects))
    monkeypatch.setattr(app.state, "runtime", runtime, raising=False)
    transport = httpx.ASGITransport(app=app, client=(host, 1234))
    headers = {"X-API-Key": header} if header is not None else {}
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/brands", headers=headers)
    assert response.status_code == expected
    if expected == 401:
        assert response.json()["error"]["code"] == "unauthorized"
        projects.list_brands.assert_not_awaited()
    else:
        projects.list_brands.assert_awaited_once_with()
