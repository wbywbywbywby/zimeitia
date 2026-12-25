"""
人工决定接口。

运营在项目进度中找到待办编号后，向对应接口提交决定。
接口检查请求并交给待办服务登记，后台任务负责恢复工作流。
"""

from fastapi import APIRouter, Depends

from app.api.dependencies import Operator, check_verified_sources, current_operator, get_services
from app.api.schemas.requests import DecisionAccepted, DraftDecision, ReleaseDecision, RetryDecision, TopicDecision
from app.core.errors import require
from app.core.services.container import Services


router = APIRouter(prefix="/projects/{project_id}", tags=["人工决定"], dependencies=[Depends(current_operator)])


@router.post("/topics/{task_id}/decision", response_model=DecisionAccepted, status_code=202, summary="选择当前批次题目或换一批")
async def topic_decision(project_id: str, task_id: str, data: TopicDecision, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """
    提交选题决定。选定时必须指定当前批次内的候选题，换一批只需指定批次。

    Args:
        project_id: 本次创作任务的编号。
        task_id: 待办编号，用来定位这一次人工操作。
        data: 当前待办的操作类型及对应的批次、版本或发布参数。
        operator: 由身份依赖解析出的操作人及权限。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        决定编号、恢复任务编号及是否重复提交。
    """
    payload = data.model_dump()
    return await services.reviews.submit(project_id, task_id, data.action, payload, operator.id, services.topics.validator(data.action, payload))


@router.post("/drafts/{task_id}/decision", response_model=DecisionAccepted, status_code=202, summary="批准、退回或补充当前稿件证据")
async def draft_decision(project_id: str, task_id: str, data: DraftDecision, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """
    提交批准、退稿或补证决定。补证时检查资料核验权限。

    Args:
        project_id: 本次创作任务的编号。
        task_id: 待办编号，用来定位这一次人工操作。
        data: 当前待办的操作类型及对应的批次、版本或发布参数。
        operator: 由身份依赖解析出的操作人及权限。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        已接收的决定及恢复任务信息。
    """
    check_verified_sources(operator, (item.source for item in data.sources))
    payload = data.model_dump()
    return await services.reviews.submit(project_id, task_id, data.action, payload, operator.id, services.evidence.validator(data.action, payload))


@router.post("/retries/{task_id}/decision", response_model=DecisionAccepted, status_code=202, summary="仅重试失败的渠道或图片页")
async def retry_decision(project_id: str, task_id: str, data: RetryDecision, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """
    确认重新制作当前已审版本的失败项。

    Args:
        project_id: 本次创作任务的编号。
        task_id: 待办编号，用来定位这一次人工操作。
        data: 当前待办的操作类型及对应的批次、版本或发布参数。
        operator: 由身份依赖解析出的操作人及权限。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        已接收的决定及恢复任务信息。
    """
    payload = data.model_dump()
    async def validate(conn, task):
        """按待办类型检查决定内容是否有效。"""
        require(payload["approved_version_id"] == task["target_id"], "stale_generation_retry", "重试目标版本已变化")
        return payload
    return await services.reviews.submit(project_id, task_id, data.action, payload, operator.id, validate)


@router.post("/releases/{task_id}/decision", response_model=DecisionAccepted, status_code=202, summary="预览后选择手动导出或明确确认自动发布")
async def release_decision(project_id: str, task_id: str, data: ReleaseDecision, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """
    确认发布方式和目标渠道。自动发布需要确认预览产物及目标账号。

    Args:
        project_id: 本次创作任务的编号。
        task_id: 待办编号，用来定位这一次人工操作。
        data: 当前待办的操作类型及对应的批次、版本或发布参数。
        operator: 由身份依赖解析出的操作人及权限。
        services: 运行环境提供的业务服务集合。模拟模式使用内存实现。

    Returns:
        已接收的决定及恢复任务信息。
    """
    payload = data.model_dump()
    return await services.reviews.submit(project_id, task_id, data.action, payload, operator.id, services.publishing.validator(data.action, payload))
