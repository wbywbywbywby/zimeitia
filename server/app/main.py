"""
FastAPI 应用入口。

正式入口使用 PostgreSQL，模拟入口由 scripts/run_mock.py 设置 mock_mode。
两种模式共用业务路由和错误响应。
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.v1 import decisions, projects, publications
from app.api.schemas.responses import ErrorResponse
from app.bootstrap import create_runtime
from app.core.errors import DomainError


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    管理应用生命周期。

    启动时创建运行环境，模拟模式还会生成示例项目并等待首批选题就绪。
    关闭时调用运行环境的 close()，释放该模式拥有的资源。

    Args:
        app: 当前 FastAPI 应用实例。

    Returns:
        异步上下文管理器在 yield 处交出控制权，让 FastAPI 开始接收请求。
    """
    if getattr(app.state, "mock_mode", False):
        from app.mock import DEMO_BRIEF, MockRuntime
        runtime = MockRuntime()
        app.state.demo = await runtime.services.projects.create(DEMO_BRIEF, "宠物研究所")
        runtime.demo_project_id = app.state.demo["project_id"]
        await runtime.queue.join()
        if (await runtime.services.projects.get(app.state.demo["project_id"]))["status"] == "failed":
            await runtime.close()
            raise RuntimeError("模拟项目初始化失败，请查看上方日志")
    else:
        runtime = await create_runtime()
    # 把本进程的资源交给请求依赖读取。退出时由 finally 统一清理。
    app.state.runtime = runtime
    try:
        yield
    finally:
        await runtime.close()


app = FastAPI(
    title="宠物自媒体运营系统服务端",
    version="0.1.0",
    description="FastAPI + LangGraph + PostgreSQL。个人密钥模式使用 X-Operator-Id 与 X-API-Key，操作角色由服务端指定。自动发布默认使用不联网的测试适配器。",
    responses={
        401: {"model": ErrorResponse, "description": "操作人凭据无效"},
        403: {"model": ErrorResponse, "description": "角色或品牌权限不足"},
        404: {"model": ErrorResponse, "description": "目标资源不存在"},
        409: {"model": ErrorResponse, "description": "版本过期或操作与当前状态冲突"},
    },
    lifespan=lifespan,
)
# 业务路由统一使用 /api/v1 前缀，健康检查单独保留在 /health。
app.include_router(projects.router, prefix="/api/v1")
app.include_router(decisions.router, prefix="/api/v1")
app.include_router(publications.router, prefix="/api/v1")


@app.exception_handler(DomainError)
async def domain_error_handler(request: Request, exc: DomainError):
    """
    把业务异常转换为 HTTP 响应。

    Args:
        request: 当前 FastAPI 请求。
        exc: 要转换为 HTTP 响应的业务异常。

    Returns:
        带错误码、说明和详情的 JSON 响应。
    """
    return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}})


@app.get("/health", tags=["系统"], summary="检查 API 及当前数据模式")
async def health(request: Request):
    """
    检查应用当前使用的数据模式。

    Args:
        request: 当前 FastAPI 请求。

    Returns:
        模拟模式返回内存模式标识，正式模式执行一次数据库查询后返回连接状态。
    """
    if getattr(request.app.state, "mock_mode", False):
        runtime = request.app.state.runtime
        return {"status": "ok", "database": "mock", "llm": getattr(runtime.llm, "model", "local"),
                "image_model": runtime.renderer.image_model, "publisher": "test"}
    runtime = request.app.state.runtime
    await runtime.db.fetch_one("SELECT 1 AS ok")
    return {"status": "ok", "database": "postgresql", "llm": getattr(runtime.llm, "model", "local"),
            "image_model": runtime.services.xhs.renderer.image_model,
            "publisher": runtime.settings.publisher_provider}
