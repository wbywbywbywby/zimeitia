from app.api.schemas import responses

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from app.api.dependencies import Operator, current_operator, get_runtime, get_services
from app.api.schemas.requests import BackfillInput, ReplanInput
from app.bootstrap import Runtime
from app.core.services.container import Services


router = APIRouter(tags=["成品与发布"], dependencies=[Depends(current_operator)])


@router.get("/releases/{release_id}/preview", summary="查看同一已审版本的两份完整成品", response_model=responses.Preview)
async def preview(release_id: str, services: Services = Depends(get_services)):
    """读取两种渠道的完整成品预览。"""
    return await services.publishing.preview(release_id)


@router.get("/projects/{project_id}/publications", summary="逐渠道查询发布状态、错误与回执", response_model=responses.Items[responses.Publication])
async def publications(project_id: str, services: Services = Depends(get_services)):
    """列出项目的发布记录。"""
    return {"items": await services.publishing.list_publications(project_id)}


@router.get("/publications/{publication_id}", summary="查询单个渠道发布记录", response_model=responses.Publication)
async def publication(publication_id: str, services: Services = Depends(get_services)):
    """读取单条发布记录的最新状态。"""
    return await services.publishing.get_publication(publication_id)


@router.post("/publications/{publication_id}/export", status_code=201, summary="导出 ZIP；不会调用任何自动发布接口", response_model=responses.Export)
async def export(publication_id: str, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """生成可下载的手动发布素材包。"""
    result = await services.publishing.export(publication_id, operator.id)
    result["download_url"] = f"/api/v1/assets/{result['asset']['id']}/download"
    return result


@router.post("/publications/{publication_id}/backfill", summary="按渠道回填人工发布后的作品链接", response_model=responses.Publication)
async def backfill(publication_id: str, data: BackfillInput, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """保存操作者手动发布后的作品链接。"""
    return await services.publishing.backfill(publication_id, data.url, operator.id)


@router.post("/publications/{publication_id}/retry", status_code=202, summary="仅重试明确失败且平台未受理的渠道", response_model=responses.Queued)
async def retry_publication(publication_id: str, services: Services = Depends(get_services)):
    """重新排队执行明确失败的自动发布。"""
    return await services.publishing.retry_publication(publication_id)


@router.post("/publications/{publication_id}/receipt", summary="核对平台回执；不会重新发送内容", response_model=responses.Publication)
async def receipt(publication_id: str, services: Services = Depends(get_services)):
    """向平台查询发布回执。"""
    return await services.publishing.refresh_receipt(publication_id)


@router.post("/projects/{project_id}/releases/{release_id}/replan", status_code=202, summary="内容或账号变化后作废旧确认并重新预览", response_model=responses.Queued)
async def replan(project_id: str, release_id: str, data: ReplanInput, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """内容或账号变化后重新开始预览确认。"""
    return await services.publishing.request_replan(project_id, release_id, data.reason, operator.id)


@router.get("/assets/{asset_id}/download", summary="下载实际图片、HTML、Markdown 或 ZIP 文件")
async def download(asset_id: str, runtime: Runtime = Depends(get_runtime)):
    """读取导出文件并返回给客户端。"""
    asset = await runtime.services.publishing.get_asset(asset_id)
    storage = runtime.services.publishing.storage
    path = storage.resolve(asset["relative_path"])
    return FileResponse(path, media_type=asset["mime_type"], filename=path.name)
"""发布接口，提供预览、计划、导出、回填和发布状态查询。"""

