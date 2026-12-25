from fastapi import APIRouter, Depends

from app.api.dependencies import Operator, check_verified_sources, current_operator, get_services
from app.api.schemas.requests import DecisionAccepted, DraftDecision, ReleaseDecision, RetryDecision, TopicDecision
from app.core.errors import require
from app.core.services.container import Services


router = APIRouter(prefix="/projects/{project_id}", tags=["人工决定"], dependencies=[Depends(current_operator)])


@router.post("/topics/{task_id}/decision", response_model=DecisionAccepted, status_code=202, summary="选择当前批次题目或换一批")
async def topic_decision(project_id: str, task_id: str, data: TopicDecision, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """提交选题选择，并让暂停的工作流继续运行。"""
    payload = data.model_dump()
    return await services.reviews.submit(project_id, task_id, data.action, payload, operator.id, services.topics.validator(data.action, payload))


@router.post("/drafts/{task_id}/decision", response_model=DecisionAccepted, status_code=202, summary="批准、退回或补充当前稿件证据")
async def draft_decision(project_id: str, task_id: str, data: DraftDecision, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """提交稿件审核结果，并安排工作流恢复。"""
    check_verified_sources(operator, (item.source for item in data.sources))
    payload = data.model_dump()
    return await services.reviews.submit(project_id, task_id, data.action, payload, operator.id, services.evidence.validator(data.action, payload))


@router.post("/retries/{task_id}/decision", response_model=DecisionAccepted, status_code=202, summary="仅重试失败的渠道或图片页")
async def retry_decision(project_id: str, task_id: str, data: RetryDecision, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """提交成品重试决定。"""
    payload = data.model_dump()
    async def validate(conn, task):
        """按待办类型检查决定内容是否有效。"""
        require(payload["approved_version_id"] == task["target_id"], "stale_generation_retry", "重试目标版本已变化")
        return payload
    return await services.reviews.submit(project_id, task_id, data.action, payload, operator.id, validate)


@router.post("/releases/{task_id}/decision", response_model=DecisionAccepted, status_code=202, summary="预览后选择手动导出或明确确认自动发布")
async def release_decision(project_id: str, task_id: str, data: ReleaseDecision, operator: Operator = Depends(current_operator), services: Services = Depends(get_services)):
    """确认发布方式和渠道账号。"""
    payload = data.model_dump()
    return await services.reviews.submit(project_id, task_id, data.action, payload, operator.id, services.publishing.validator(data.action, payload))

"""待办决定接口，把人工审核结果交给工作流继续处理。"""

