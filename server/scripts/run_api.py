"""
FastAPI 启动入口。

使用 Uvicorn 运行应用。Windows 上显式使用 Selector 事件循环，以兼容 psycopg 的异步连接。
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn  # noqa: E402


def _selector_factory() -> type[asyncio.SelectorEventLoop]:
    """
    提供 Uvicorn 使用的事件循环工厂。

    Returns:
        Selector 事件循环类。
    """
    return asyncio.SelectorEventLoop


def run(application="app.main:app", port=8000):
    """
    在本机回环地址启动 FastAPI 服务，直到服务退出。

    Args:
        application: FastAPI 应用对象或模块导入路径。
        port: 本机监听端口。
    """
    config = uvicorn.Config(application, host="127.0.0.1", port=port, loop="asyncio")
    config.get_loop_factory = _selector_factory  # type: ignore[method-assign]
    server = uvicorn.Server(config)
    server.run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Start the PostgreSQL API")
    parser.add_argument("--port", type=int, default=8000)
    run(port=parser.parse_args().port)
