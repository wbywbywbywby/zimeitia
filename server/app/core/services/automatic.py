"""自动发布、平台回执和明确失败后的重试。"""

from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import DomainError, require
from app.core.services.publishing import PublishingService
from app.infrastructure.jobs.queue import enqueue


async def _reject_queued(publishing, publication, status, code, message):
    await publishing.db.execute(
        "UPDATE publications SET status = %s, error = %s, updated_at = now() "
        "WHERE id = %s AND status = 'queued' AND attempts = %s",
        (status, Jsonb({"code": code, "message": message}), publication["id"], publication["attempts"]),
    )
    return await publishing.get_publication(publication["id"])


async def execute(publishing: PublishingService, publication_id: str) -> dict[str, Any]:
    """
    执行单个渠道的自动发布。

    核对发布计划和账号授权，再尝试领取发送权。
    已有平台编号或结果待核实时改为查询回执。

    Args:
        publishing: 发布记录、成品和平台适配器的访问入口。
        publication_id: 单个渠道的发布记录编号。

    Returns:
        当前发布记录，包含处理状态、回执或错误说明。
    """
    publication = await publishing.get_publication(publication_id)
    require(publication["mode"] == "auto", "not_auto_publication", "该记录不是自动发布任务")
    status = publication["status"]
    if status == "succeeded":
        await publishing.mark_project_if_published(publication)
        return publication
    if status in {"processing", "result_unknown"}:
        # 平台可能已收到请求但本地没拿到答复，先查询回执，避免重复发内容。
        return await _receipt(publishing, publication)
    if status != "queued":
        return publication

    plan = await publishing.db.fetch_one(
        "SELECT p.id, p.channels, p.account_ids FROM publish_plans p "
        "JOIN publish_confirmations c ON c.plan_id = p.id AND c.valid "
        "AND c.project_id = p.project_id AND c.release_id = p.release_id "
        "WHERE p.id = %s AND p.project_id = %s AND p.release_id = %s "
        "AND p.status = 'confirmed' AND p.mode = 'auto'",
        (publication["plan_id"], publication["project_id"], publication["release_id"]),
    )
    if not plan:
        return await _reject_queued(
            publishing, publication, "invalidated", "validation_failed", "计划或确认已失效",
        )

    channel = publication["channel"]
    account_id = publication["target_account_id"]
    account = await publishing.db.fetch_one(
        "SELECT a.authorized, a.provider FROM channel_accounts a JOIN projects p ON p.brand_id = a.brand_id "
        "WHERE p.id = %s AND a.id = %s AND a.channel = %s",
        (publication["project_id"], account_id, channel),
    )
    if channel not in plan["channels"] or plan["account_ids"].get(channel) != account_id or not account:
        return await _reject_queued(
            publishing, publication, "invalidated", "stale_confirmation", "成品、渠道或目标账号已变化，旧确认已失效",
        )
    if not account["authorized"] or account["provider"] != publishing.publisher.provider:
        return await _reject_queued(
            publishing, publication, "failed", "platform_authorization_missing", "目标账号授权已失效，可选择手动导出",
        )

    release = await publishing.get_release(publication["release_id"])
    content = await publishing.channel_preview(release, channel)
    # 原子领取已核对的目标，避免并发修改或重复执行把内容发到其他账号。
    claimed = await publishing.db.fetch_one(
        "UPDATE publications SET status = 'processing', attempts = attempts + 1, updated_at = now() "
        "WHERE id = %s AND status = 'queued' AND channel = %s AND target_account_id = %s "
        "AND plan_id = %s AND release_id = %s AND attempts = %s RETURNING *",
        (publication_id, channel, account_id, plan["id"], publication["release_id"], publication["attempts"]),
    )
    if not claimed:
        return await publishing.get_publication(publication_id)
    publication = {**claimed, "source_version_id": release["source_version_id"]}
    task_id, platform_receipt, error = None, None, None
    try:
        submitted = await publishing.publisher.submit(channel, publication, content)
        # 平台响应缺少编号时无法确认是否已受理，保留回执并标记为待核实。
        task_id = submitted.get("platform_task_id")
        platform_receipt = submitted.get("receipt")
        status = "processing" if task_id else "result_unknown"
    except DomainError as exc:
        status, error = "failed", {"code": exc.code, "message": exc.message}
    except Exception as exc:
        status, error = "result_unknown", {"code": "submit_result_unknown", "message": str(exc)}
    publication = await _save_result(publishing, publication, status, task_id, platform_receipt, error)
    if task_id and publication["status"] == "processing":
        return await _receipt(publishing, publication)
    return publication


async def _receipt(publishing: PublishingService, publication: dict[str, Any]) -> dict[str, Any]:
    """查询平台回执并更新本地发布状态。"""
    try:
        result = await publishing.publisher.receipt(publication["channel"], publication)
        status = result["status"] if result["status"] in {"processing", "succeeded", "failed", "result_unknown"} else "result_unknown"
        error = {"message": "平台结果待核实，禁止直接重复发送"} if status == "result_unknown" else None
        task_id, receipt = result.get("platform_task_id"), result.get("receipt")
    except Exception as exc:
        status, error = "result_unknown", {"code": "receipt_check_failed", "message": str(exc)}
        task_id, receipt = None, publication["receipt"]
    publication = await _save_result(publishing, publication, status, task_id, receipt, error)
    if publication["status"] == "succeeded":
        await publishing.mark_project_if_published(publication)
    return publication


async def _save_result(publishing, publication, status, task_id, receipt, error):
    row = await publishing.db.fetch_one(
        "UPDATE publications SET status = %s, platform_task_id = COALESCE(%s, platform_task_id), "
        "receipt = %s, error = %s, updated_at = now() WHERE id = %s "
        "AND status IN ('processing', 'result_unknown') AND attempts = %s "
        "AND platform_task_id IS NOT DISTINCT FROM %s RETURNING *",
        (status, task_id, Jsonb(receipt), Jsonb(error), publication["id"], publication["attempts"], publication["platform_task_id"]),
    )
    return {**row, "source_version_id": publication["source_version_id"]} if row else await publishing.get_publication(publication["id"])


async def refresh_receipt(publishing: PublishingService, publication_id: str) -> dict[str, Any]:
    """仅对进行中或结果未知的任务刷新平台回执。"""
    publication = await publishing.get_publication(publication_id)
    if publication["mode"] == "auto" and publication["status"] in {"processing", "result_unknown"}:
        return await _receipt(publishing, publication)
    return publication


async def retry_publication(publishing: PublishingService, publication_id: str) -> dict[str, Any]:
    """
    为明确失败且没有平台任务编号的自动发布重新排队。

    Args:
        publishing: 发布记录和队列的访问入口。
        publication_id: 单个渠道的发布记录编号。

    Returns:
        发布编号、重试任务编号和排队状态。
    """
    async with publishing.db.transaction() as conn:
        publication = await publishing.get_publication(publication_id, conn=conn)
        require(publication["mode"] == "auto" and publication["status"] == "failed", "publication_retry_not_allowed", "只有明确失败且未获平台受理的渠道可以重试")
        # 有平台任务编号代表平台可能已经接收，不能把它当普通失败重新发送。
        require(not publication["platform_task_id"], "receipt_check_required", "平台已受理或结果未知，必须先核对回执，不能重新发送")
        plan = await conn.execute(
            "SELECT 1 FROM publish_plans p JOIN publish_confirmations c ON c.plan_id = p.id AND c.valid "
            "WHERE p.id = %s AND p.status = 'confirmed'",
            (publication["plan_id"],),
        )
        require(await plan.fetchone() is not None, "invalid_publish_plan", "旧计划或确认已失效，请重新预览")
        await conn.execute("UPDATE publications SET status = 'queued', error = NULL, updated_at = now() WHERE id = %s", (publication_id,))
        job_id = await enqueue(conn, publication["project_id"], "publication",
                               {"publication_id": publication_id}, f"publication:{publication_id}")
        return {"publication_id": publication_id, "job_id": job_id, "status": "queued"}
