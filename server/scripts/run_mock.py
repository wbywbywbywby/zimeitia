"""
本地模拟启动入口。

由 start-mock.bat 调用。在同一个进程中启动 API、模拟工作流和后台任务。
默认检查 8000 端口，若已有旧版服务或端口被占用则依次尝试 8001 至 8009。
"""
import argparse
import threading
import time
import webbrowser

import httpx
from fastapi import Depends
from fastapi.responses import HTMLResponse, RedirectResponse

from run_api import run
from app.api.dependencies import Operator, current_operator
from app.main import app
from app.config import get_settings
from app.core.errors import DomainError
from app.mock import DEMO_BRIEF


def register_mock_ui(app):
    """Register the operator page and demo helpers on the mock application."""
    @app.get("/ui", include_in_schema=False)
    async def ui():
        return HTMLResponse(
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>模拟服务</title>'
            '<p>旧模拟页面已退役。请运行项目根目录的 <code>start.bat</code> 打开 Vue 工作台，'
            '或访问 <a href="/docs">/docs</a> 调试接口。</p></html>'
        )

    @app.get("/", include_in_schema=False)
    async def root():
        return RedirectResponse("/ui")

    @app.get("/demo", tags=["模拟数据"], summary="查看示例项目和当前待办")
    async def demo(operator: Operator = Depends(current_operator)):
        runtime = app.state.runtime
        project_id = app.state.demo["project_id"]
        project = await runtime.services.projects.get(project_id)
        if operator.brand_ids is not None and project["brand_id"] not in operator.brand_ids:
            raise DomainError("forbidden", "无权访问该品牌资源", status_code=403)
        return {
            "project": project,
            "topics": await runtime.services.topics.list_batches(project_id),
            "example_request": {"brand_name": "宠物研究所", "brief": DEMO_BRIEF},
        }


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
            if health.get("image_model") != settings.active_image_model:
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


def open_ui(port: int, expected: dict) -> None:
    """
    等模拟服务就绪后在默认浏览器打开网页操作台。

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
    app.description = (
        "请运行项目根目录的 start.bat 打开 Vue 工作台：填题目、选选题、审稿、预览、导出都在页面上完成。\n\n"
        "本页 /docs 是接口调试页。手动调用顺序：POST /api/v1/projects 新建任务 → "
        "GET /api/v1/projects/{project_id} 查进度与待办 → 按待办类型提交决定 → "
        "预览成品后选择手动导出或模拟自动发布。\n\n"
        "本地模拟数据只存在内存里，重启后清空；不会真的发布到小红书或公众号。"
        "/demo 可查看示例项目和当前待办。"
    )
    app.swagger_ui_parameters = {
        "tryItOutEnabled": True,
        "docExpansion": "list",
        "defaultModelsExpandDepth": -1,
        "persistAuthorization": True,
    }

    register_mock_ui(app)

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
        for candidate in range(8001, 8010):
            if status in {"ready", "free"}:
                break
            port = candidate
            status = mock_status(port, expected)
    if status in {"outdated", "occupied"}:
        parser.error(f"Port {port} is in use. Choose another port with --port.")

    print(f"配图模型: {get_settings().active_image_model}", flush=True)
    print("请运行项目根目录的 start.bat 打开 Vue 工作台。", flush=True)
    print(f"接口调试页: http://127.0.0.1:{port}/docs", flush=True)
    print(f"示例项目 JSON: http://127.0.0.1:{port}/demo", flush=True)
    if status == "ready":
        if args.open:
            webbrowser.open(f"http://127.0.0.1:{port}/docs")
        print("模拟服务已在运行。")
    else:
        if args.open:
            threading.Thread(target=open_ui, args=(port, expected), daemon=True).start()
        run(app, port)
