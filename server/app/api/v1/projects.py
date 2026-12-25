from app.api.schemas import responses
from fastapi import APIRouter, Depends

from app.api.dependencies import Operator, check_verified_sources, current_operator, get_services
from app.api.schemas.requests import ProjectCreate, ProjectCreated
from app.core.errors import DomainError
from app.core.services.container import Services


router = APIRouter(tags=["创作任务"], dependencies=[Depends(current_operator)])


@router.post("/projects", response_model=ProjectCreated, status_code=202, summary="创建创作任务并交给 Worker")
async def create_project(data: ProjectCreate, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """接收项目资料，创建项目并排入后台创作任务。"""
    if operator.brand_ids is not None and data.brand_id not in operator.brand_ids:
        raise DomainError("forbidden", "请选择有权访问的品牌", status_code=403)
    check_verified_sources(operator, data.brief.references)
    brief = data.brief.model_dump()
    return await services.projects.create(brief, data.brand_name, brand_id=data.brand_id)


@router.get("/projects/{project_id}", summary="查询进度、当前待办和允许操作", response_model=responses.Progress)
async def project_progress(project_id: str, services: Services = Depends(get_services)):
    """读取项目状态和当前进行到的步骤。"""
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
    """返回稿件使用的资料和关联关系。"""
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
    """查询后台任务是否完成或失败。"""
    row = await services.projects.get_job(job_id)
    if not row:
        raise DomainError("job_not_found", "后台任务不存在", status_code=404)
    return row

"""项目接口，负责创建项目并读取项目当前进度。"""

