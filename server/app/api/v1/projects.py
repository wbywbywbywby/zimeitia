"""
创作任务接口。

创建项目后返回任务编号。使用项目编号查询待办和各阶段产物，使用后台任务编号查询某次执行状态。
"""

from app.api.schemas import responses
from fastapi import APIRouter, Depends, Query

from app.api.dependencies import Operator, check_verified_sources, current_operator, get_services
from app.api.schemas.requests import ProjectCreate, ProjectCreated
from app.core.errors import DomainError
from app.core.services.container import Services


router = APIRouter(tags=["创作任务"], dependencies=[Depends(current_operator)])


@router.get("/projects", response_model=responses.Items[responses.ProjectSummary], summary="列出最近更新的创作任务")
async def list_projects(
    status: str | None = Query(None, min_length=1),
    brand_id: str | None = Query(None, min_length=1),
    limit: int = Query(50, ge=1, le=100),
    operator: Operator = Depends(current_operator),
    services: Services = Depends(get_services),
):
    """仅返回当前操作人可访问的项目，按最近更新时间降序排列。"""
    brand_ids = operator.brand_ids
    if brand_id is not None:
        if brand_ids is not None and brand_id not in brand_ids:
            raise DomainError("forbidden", "无权访问该品牌资源", status_code=403)
        brand_ids = [brand_id]
    return {"items": await services.projects.list_projects(brand_ids, status, limit)}


@router.get("/brands", response_model=responses.Items[responses.Brand], summary="列出可用品牌")
async def list_brands(operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """列出创建创作任务时可复用的品牌。"""
    return {"items": await services.projects.list_brands(operator.brand_ids)}


@router.post("/projects", response_model=ProjectCreated, status_code=202, summary="创建创作任务并交给 Worker")
async def create_project(data: ProjectCreate, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """
    创建创作任务并排入后台队列。

    Args:
        data: 创作要求以及已有品牌编号或新品牌名称。
        operator: 由身份依赖解析出的操作人及权限。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        品牌、项目、工作流线程和任务编号。HTTP 202 表示已接收。
    """
    if operator.brand_ids is not None:
        if data.brand_id is None:
            raise DomainError("forbidden", "当前账号不能新建品牌，请选择有权访问的品牌", status_code=403)
        if data.brand_id not in operator.brand_ids:
            raise DomainError("forbidden", "请选择有权访问的品牌", status_code=403)
    check_verified_sources(operator, data.brief.references)
    brief = data.brief.model_dump()
    return await services.projects.create(brief, data.brand_name, brand_id=data.brand_id)


@router.get("/projects/{project_id}", summary="查询进度、当前待办和允许操作", response_model=responses.Progress)
async def project_progress(project_id: str, services: Services = Depends(get_services)):
    """
    查询当前创作进度和待办。

    Args:
        project_id: 本次创作任务的编号。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        项目状态、允许操作、最新稿件摘要和成品组合信息。
    """
    return await services.projects.get(project_id)


@router.get("/projects/{project_id}/topics", summary="查询全部候选批次", response_model=responses.Items[responses.Batch])
async def topics(project_id: str, services: Services = Depends(get_services)):
    """返回项目生成的选题批次。"""
    return {"items": await services.topics.list_batches(project_id)}


@router.get("/projects/{project_id}/manuscripts", summary="查询完整稿件与版本历史", response_model=responses.Items[responses.Manuscript])
async def manuscripts(project_id: str, services: Services = Depends(get_services)):
    """返回项目的稿件版本。"""
    return {"items": await services.manuscripts.list_versions(project_id)}


@router.get("/projects/{project_id}/sources", summary="查询当前或指定资料集、证据关联", response_model=responses.SourceSet)
async def sources(project_id: str, source_set_id: str | None = None, services: Services = Depends(get_services)):
    """
    查询项目资料及主张证据关联。

    Args:
        project_id: 本次创作任务的编号。
        source_set_id: 可选的资料集编号，省略时使用最新稿件关联的资料集。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        指定资料集或最新稿件使用的资料集。没有可用资料集时返回 404。
    """
    if not source_set_id:
        row = (await services.projects.get(project_id))["latest_manuscript"]
        if not row:
            raise DomainError("source_set_not_found", "尚未创建资料集", status_code=404)
        source_set_id = row["source_set_id"]
    source_set = await services.evidence.list_sources(source_set_id)
    if source_set["project_id"] != project_id:
        raise DomainError("source_set_not_found", "资料集不属于当前任务", status_code=404)
    return source_set


@router.get("/projects/{project_id}/reviews", summary="查询人工操作历史", response_model=responses.Items[responses.Review])
async def reviews(project_id: str, services: Services = Depends(get_services)):
    """返回需要人工处理的待办及历史决定。"""
    return {"items": await services.reviews.history(project_id)}


@router.get("/projects/{project_id}/outputs", summary="查询双渠道生成版本和失败原因", response_model=responses.Items[responses.Product])
async def outputs(project_id: str, services: Services = Depends(get_services)):
    """返回项目生成的渠道成品。"""
    return {"items": await services.projects.list_products(project_id)}


@router.get("/projects/{project_id}/accounts", summary="查询可选目标账号及授权状态", response_model=responses.Items[responses.Account])
async def accounts(project_id: str, channel: str | None = None, services: Services = Depends(get_services)):
    """列出当前品牌可使用的平台账号。"""
    return {"items": await services.projects.list_accounts(project_id, channel)}


@router.get("/jobs/{job_id}", summary="查询后台任务状态", response_model=responses.Job)
async def job(job_id: str, services: Services = Depends(get_services)):
    """
    查询单次后台执行结果。

    Args:
        job_id: 后台任务编号。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        任务类型、状态、执行次数及可用的错误信息。
    """
    row = await services.projects.get_job(job_id)
    if not row:
        raise DomainError("job_not_found", "后台任务不存在", status_code=404)
    return row
