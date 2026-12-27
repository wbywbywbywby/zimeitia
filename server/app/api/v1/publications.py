"""
成品和发布接口。

按成品组合查看两份预览，按渠道发布记录处理导出、回填、重试和回执。
文件下载使用 asset_id，服务端根据记录解析真实文件路径。
"""

from app.api.schemas import responses

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from app.api.dependencies import current_operator, get_runtime, get_services
from app.api.schemas.requests import BackfillInput, ReplanInput
from app.bootstrap import Runtime
from app.core.services import automatic, manual
from app.core.services.container import Services


router = APIRouter(tags=["成品与发布"], dependencies=[Depends(current_operator)])


@router.get("/releases/{release_id}/preview", summary="查看同一已审版本的两份完整成品", response_model=responses.Preview)
async def preview(release_id: str, services: Services = Depends(get_services)):
    """
    读取一份已审稿件对应的两个渠道成品。

    Args:
        release_id: 预览中两份渠道成品的组合编号。
        services: 运行环境提供的业务服务集合。

    Returns:
        小红书图片和文案、公众号排版稿及各版本编号。
    """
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
async def export(publication_id: str, operator_id: str = Depends(current_operator), services: Services = Depends(get_services)):
    """
    导出指定渠道的手动发布素材。

    Args:
        publication_id: 单个渠道的发布记录编号。
        operator_id: 服务端提供的固定审计标识。
        services: 运行环境提供的业务服务集合。

    Returns:
        ZIP 文件信息、下载地址及是否重复导出。
    """
    result = await manual.export(services.publishing, publication_id, operator_id)
    result["download_url"] = f"/api/v1/assets/{result['asset']['id']}/download"
    return result


@router.post("/publications/{publication_id}/backfill", summary="按渠道回填人工发布后的作品链接", response_model=responses.Publication)
async def backfill(publication_id: str, data: BackfillInput, operator_id: str = Depends(current_operator), services: Services = Depends(get_services)):
    """
    保存手动发布的作品地址，校验链接和渠道是否匹配。

    Args:
        publication_id: 单个渠道的发布记录编号。
        data: 经过接口模型校验的请求体。
        operator_id: 服务端提供的固定审计标识。
        services: 运行环境提供的业务服务集合。

    Returns:
        更新后的渠道发布记录。
    """
    return await manual.backfill(services.publishing, publication_id, data.url, operator_id)


@router.post("/publications/{publication_id}/retry", status_code=202, summary="仅重试明确失败且平台未受理的渠道", response_model=responses.Queued)
async def retry_publication(publication_id: str, services: Services = Depends(get_services)):
    """重新排队执行明确失败的自动发布。"""
    return await automatic.retry_publication(services.publishing, publication_id)


@router.post("/publications/{publication_id}/receipt", summary="核对平台回执；不会重新发送内容", response_model=responses.Publication)
async def receipt(publication_id: str, services: Services = Depends(get_services)):
    """向平台查询发布回执。"""
    return await automatic.refresh_receipt(services.publishing, publication_id)


@router.post("/projects/{project_id}/releases/{release_id}/replan", status_code=202, summary="内容或账号变化后作废旧确认并重新预览", response_model=responses.Queued)
async def replan(project_id: str, release_id: str, data: ReplanInput, operator_id: str = Depends(current_operator), services: Services = Depends(get_services)):
    """内容或账号变化后重新开始预览确认。"""
    return await services.publishing.request_replan(project_id, release_id, data.reason, operator_id)


@router.get("/assets/{asset_id}/download", summary="下载实际图片、HTML、Markdown 或 ZIP 文件")
async def download(asset_id: str, runtime: Runtime = Depends(get_runtime)):
    """
    根据素材编号读取已登记的文件。

    Args:
        asset_id: 图片、排版稿或导出包的文件编号。
        runtime: 当前进程的运行环境。

    Returns:
        供客户端下载的图片、排版稿或 ZIP 文件响应。
    """
    asset = await runtime.services.publishing.get_asset(asset_id)
    storage = runtime.services.publishing.storage
    path = storage.resolve(asset["relative_path"])
    return FileResponse(path, media_type=asset["mime_type"], filename=path.name)
