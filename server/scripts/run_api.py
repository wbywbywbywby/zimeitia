"""FastAPI 启动入口：Windows 上强制 uvicorn 使用 Selector 事件循环。

uvicorn 0.58 在 Windows 上会硬编码返回 ProactorEventLoop 作为循环工厂，
而 psycopg 异步模式不支持 Proactor 循环，因此本入口覆盖循环工厂。
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn  # noqa: E402


def _selector_factory() -> type[asyncio.SelectorEventLoop]:
    return asyncio.SelectorEventLoop


def run(application="app.main:app", port=8000):
    config = uvicorn.Config(application, host="127.0.0.1", port=port, loop="asyncio")
    config.get_loop_factory = _selector_factory  # type: ignore[method-assign]
    server = uvicorn.Server(config)
    server.run()


if __name__ == "__main__":
    run()
