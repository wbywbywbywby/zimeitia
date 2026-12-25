"""The mock HTTP route serves the merged runtime operator page."""

import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_mock import register_mock_ui


@pytest.mark.asyncio
async def test_get_ui_contains_evidence_form_and_model_status():
    app = FastAPI()
    register_mock_ui(app)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/ui")

    assert response.status_code == 200
    for text in ("补充兽医依据", "我已核对原始资料", "退回并删除诊疗表述", "配图模型"):
        assert text in response.text
