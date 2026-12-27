"""
FastAPI 应用入口。

启动时连接 PostgreSQL，关闭时释放运行资源。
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

    启动时创建运行环境，关闭时调用 close() 释放资源。

    Args:
        app: 当前 FastAPI 应用实例。

    Returns:
        异步上下文管理器在 yield 处交出控制权，让 FastAPI 开始接收请求。
    """
    runtime = await create_runtime()
    # 把本进程的资源交给请求依赖读取。退出时由 finally 统一清理。
    app.state.runtime = runtime
    try:
        yield
    finally:
        await runtime.close()


app = FastAPI(
    title="宠物自媒体运营系统服务端",
    version="0.2.0",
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


@app.get("/health", tags=["系统"], summary="检查 API 及数据库连接")
async def health(request: Request):
    """
    检查数据库连接。

    Args:
        request: 当前 FastAPI 请求。

    Returns:
        查询 PostgreSQL 后返回连接状态及模型和发布配置。
    """
    runtime = request.app.state.runtime
    await runtime.db.fetch_one("SELECT 1 AS ok")
    return {"status": "ok", "api_version": app.version, "database": "postgresql", "llm": getattr(runtime.llm, "model", "local"),
            "image_model": runtime.services.xhs.renderer.image_model,
            "publisher": runtime.settings.publisher_provider}
