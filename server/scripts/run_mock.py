"""
本地模拟启动入口。

由 start-mock.bat 调用。在同一个进程中启动 API、模拟工作流和后台任务。
默认检查 8000 端口，若已有旧版服务或端口被占用则依次尝试 8001 和 8002。
"""
import argparse
import threading
import time
import webbrowser

import httpx

from run_api import run
from app.main import app
from app.config import get_settings
from app.mock import DEMO_BRIEF


def mock_status(port: int, expected: dict) -> str:
    """
    检查指定端口的服务类型和接口分组是否匹配。

    Args:
        port: 本机监听端口。
        expected: 当前代码生成的接口路径、方法和分组信息。

    Returns:
        ready 表示可复用，outdated 表示分组已过时，free 表示可尝试启动，occupied 表示端口被占用。
    """
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=1, trust_env=False) as client:
            health = client.get("/health").json()
            if health.get("database") != "mock":
                return "occupied"
            settings = get_settings()
            if health.get("llm") != ("local" if settings.use_local_llm else settings.llm_model):
                return "outdated"
            paths = client.get("/openapi.json").json()["paths"]
            for path, methods in expected.items():
                for method, operation in methods.items():
                    if paths.get(path, {}).get(method, {}).get("tags") != operation["tags"]:
                        return "outdated"
            return "ready"
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return "free"
    except (httpx.HTTPError, ValueError, AttributeError, KeyError):
        return "occupied"


def open_docs(port: int, expected: dict) -> None:
    """
    等模拟服务就绪后在默认浏览器打开接口操作页面。

    Args:
        port: 本机监听端口。
        expected: 当前代码生成的接口路径、方法和分组信息。
    """
    for _ in range(60):
        if mock_status(port, expected) == "ready":
            webbrowser.open(f"http://127.0.0.1:{port}/docs")
            return
        time.sleep(0.25)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int)
    parser.add_argument("--open", action="store_true", help="Open the API documentation in a browser")
    args = parser.parse_args()
    app.state.mock_mode = True
    app.title = "宠物自媒体运营系统 · 本地模拟"
    app.description = "本地模拟数据，重启后清空。可在 /demo 查看示例任务，或使用 /api/v1/projects 创建新任务。"

    @app.get("/demo", tags=["模拟数据"], summary="查看示例项目和当前待办")
    async def demo():
        runtime = app.state.runtime
        project_id = app.state.demo["project_id"]
        return {
            "project": await runtime.services.projects.get(project_id),
            "topics": await runtime.services.topics.list_batches(project_id),
            "example_request": {"brand_name": "宠物研究所", "brief": DEMO_BRIEF},
        }

    # 仅修改本地模拟的 Swagger 分组标题，保留正式服务的接口标签。
    filenames = {
        "创作任务": "projects.py",
        "人工决定": "decisions.py",
        "成品与发布": "publications.py",
        "系统": "main.py",
        "模拟数据": "run_mock.py",
    }
    for operations in app.openapi()["paths"].values():
        for operation in operations.values():
            operation["tags"] = [f"{tag}（{filenames[tag]}）" for tag in operation["tags"]]

    expected = app.openapi()["paths"]
    port = args.port if args.port is not None else 8000
    status = mock_status(port, expected)
    if args.port is None:
        # 旧模拟服务可能仍在保留用户数据，换端口启动匹配当前模型的实例。
        for candidate in (8001, 8002):
            if status in {"ready", "free"}:
                break
            port = candidate
            status = mock_status(port, expected)
    if status in {"outdated", "occupied"}:
        parser.error(f"Port {port} is in use. Choose another port with --port.")

    print(f"Mock API: http://127.0.0.1:{port}/docs", flush=True)
    print(f"Demo: http://127.0.0.1:{port}/demo", flush=True)
    if status == "ready":
        if args.open:
            webbrowser.open(f"http://127.0.0.1:{port}/docs")
        print("Mock server is already running. Use the links above.")
    else:
        if args.open:
            threading.Thread(target=open_docs, args=(port, expected), daemon=True).start()
        run(app, port)
