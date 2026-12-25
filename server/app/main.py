from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.v1 import decisions, projects, publications
from app.api.schemas.responses import ErrorResponse
from app.bootstrap import create_runtime
from app.core.errors import DomainError


@asynccontextmanager
async def lifespan(app: FastAPI):
    """在服务启动时连接依赖，并在退出时统一关闭。"""
    if getattr(app.state, "mock_mode", False):
        from app.mock import DEMO_BRIEF, MockRuntime
        runtime = MockRuntime()
        app.state.demo = await runtime.services.projects.create(DEMO_BRIEF, "宠物研究所")
        await runtime.queue.join()
        if (await runtime.services.projects.get(app.state.demo["project_id"]))["status"] == "failed":
            await runtime.close()
            raise RuntimeError("模拟项目初始化失败，请查看上方日志")
    else:
        runtime = await create_runtime()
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
app.include_router(projects.router, prefix="/api/v1")
app.include_router(decisions.router, prefix="/api/v1")
app.include_router(publications.router, prefix="/api/v1")


@app.exception_handler(DomainError)
async def domain_error_handler(request: Request, exc: DomainError):
    """把业务错误转换成稳定的 HTTP 错误响应。"""
    return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}})


@app.get("/health", tags=["系统"], summary="检查 API 及当前数据模式")
async def health(request: Request):
    """返回服务存活状态。"""
    if getattr(request.app.state, "mock_mode", False):
        return {"status": "ok", "database": "mock", "llm": "local", "publisher": "test"}
    await request.app.state.runtime.db.fetch_one("SELECT 1 AS ok")
    return {"status": "ok", "database": "postgresql", "publisher": request.app.state.runtime.settings.publisher_provider}

"""启动 FastAPI 服务，并把业务路由和基础设施接到一起。"""

