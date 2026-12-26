"""The mock HTTP route serves the merged runtime operator page."""

import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_mock import register_mock_ui


@pytest.mark.asyncio
async def test_get_ui_points_to_workbench_and_docs():
    app = FastAPI()
    register_mock_ui(app)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/ui")

    assert response.status_code == 200
    assert "start.bat" in response.text
    assert "Vue" in response.text
    assert 'href="/docs"' in response.text
    assert "/demo" in app.openapi()["paths"]
