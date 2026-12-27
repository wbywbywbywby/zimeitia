"""
发布预览、计划和确认服务。

release_id 标识两份成品的组合，publication_id 标识某个渠道的一次发布。
运营确认的内容、账号和发布方式会在后续执行前再次核对。
"""

from typing import Any

from psycopg.types.json import Jsonb

from app.core.channels.wechat import WechatService
from app.core.channels.xiaohongshu import XiaohongshuService
from app.core.errors import require
from app.core.ids import new_id, stable_id
from app.core.rollback import save_stage
from app.core.services.projects import set_progress
from app.core.services.reviews import ReviewService
from app.core.state import AgentState
from app.infrastructure.jobs.queue import enqueue
from app.infrastructure.publishers import Publisher
from app.infrastructure.storage import FileStorage


def validate_account(channel, account, provider):
    require(account is not None, "invalid_target_account", f"{channel} 目标账号不属于当前品牌")
    require(account["authorized"] and account["provider"] == provider,
            "platform_authorization_missing", f"{channel} 目标账号未授权，可选择手动导出", status_code=422)


class PublishingService:
    def __init__(self, db, reviews: ReviewService, xhs: XiaohongshuService, wechat: WechatService, storage: FileStorage, publisher: Publisher) -> None:
        """
        组装发布预览、登记和账号确认所需的服务。

        Args:
            db: 业务数据库访问对象。
            reviews: 待办和人工决定服务。
            xhs: 小红书成品服务。
            wechat: 公众号成品服务。
            storage: 本地文件存储，负责解析相对路径及读取文件。
            publisher: 平台发布器，提供提交及回执查询。
        """
        self.db = db
        self.reviews = reviews
        self.xhs = xhs
        self.wechat = wechat
        self.storage = storage
        self.publisher = publisher

    async def prepare_release(self, project_id: str, source_version_id: str, xhs_result: dict[str, Any], wechat_result: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """
        核对双方成品是否都已就绪且来自同一版本，创建预览组合和待办。

        Args:
            project_id: 本次创作任务的编号。
            source_version_id: 两份成品共同使用的已审稿件版本编号。
            xhs_result: 小红书成品编号、来源版本及制作结果。
            wechat_result: 公众号成品编号、来源版本及制作结果。

        Returns:
            成品组合记录及运营预览待办。
        """
        require(xhs_result["status"] == "ready" and wechat_result["status"] == "ready", "outputs_not_ready", "两份成品均合格后才能预览")
        require(xhs_result["source_version_id"] == source_version_id and wechat_result["source_version_id"] == source_version_id, "release_source_mismatch", "两份成品必须来自同一已审版本")
        # 版本和两份成品编号共同确定一个发布组合，重复运行会得到同一个 release_id。
        # 旧检查点和阶段快照使用 product_id 保存成品编号。
        xhs_id = xhs_result.get("id") or xhs_result["product_id"]
        wechat_id = wechat_result.get("id") or wechat_result["product_id"]
        release_id = stable_id("release", source_version_id, xhs_id, wechat_id)
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO releases(id, project_id, source_version_id, xhs_product_id, wechat_product_id) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET id = EXCLUDED.id RETURNING *",
                (release_id, project_id, source_version_id, xhs_id, wechat_id),
            )
            release = await cursor.fetchone()
            await self._invalidate_plans(conn, project_id, release_id)
            pending = await self.reviews.create_task(project_id, "release_preview", release_id, ["manual", "auto"], {"release_id": release_id, "xhs_product_id": xhs_id, "wechat_product_id": wechat_id}, conn=conn)
        return release, pending

    async def validate_decision(self, conn, task, payload: dict[str, Any]) -> None:
        """检查发布决定，包括预览内容、渠道以及自动发布账号确认和授权。"""
        release_id = task["target_id"]
        require(task["type"] == "release_preview" and payload.get("release_id") == release_id,
                "stale_release", "成品组合已变化，请重新预览")
        require(payload.get("previewed") is True, "complete_preview_required", "必须先完整预览两份成品", status_code=422)
        cursor = await conn.execute(
            "SELECT xhs_product_id, wechat_product_id FROM releases WHERE id = %s AND project_id = %s",
            (release_id, task["project_id"]),
        )
        release = await cursor.fetchone()
        require(release is not None, "stale_release", "成品组合已变化，请重新预览")
        require(sorted(payload["previewed_product_ids"]) == sorted((release["xhs_product_id"], release["wechat_product_id"])),
                "complete_preview_required", "预览产物编号与当前成品组合不一致")
        channels = payload["channels"]
        require(channels and len(channels) == len(set(channels)),
                "invalid_channels", "发布渠道必须包含 xhs 或 wechat 且不能重复", status_code=422)
        if payload["action"] == "auto":
            require(payload["confirm"], "explicit_confirmation_required", "自动发布必须明确确认当前成品、渠道和账号")
            account_ids = payload["account_ids"]
            require(set(account_ids) == set(channels), "account_confirmation_required", "每个自动发布渠道都必须明确选择目标账号")
            cursor = await conn.execute(
                "SELECT a.id, a.channel, a.authorized, a.provider FROM channel_accounts a "
                "JOIN projects p ON p.brand_id = a.brand_id WHERE p.id = %s AND a.id = ANY(%s)",
                (task["project_id"], list(account_ids.values())),
            )
            accounts = {(row["channel"], row["id"]): row for row in await cursor.fetchall()}
            for channel in channels:
                validate_account(channel, accounts.get((channel, account_ids[channel])), self.publisher.provider)

    async def confirm_and_register(self, state: AgentState, decision: dict[str, Any]) -> dict[str, Any]:
        """确认、回退快照、发布记录和自动任务一起提交。"""
        async with self.db.transaction() as conn:
            plan, confirmation = await self._create_plan(conn, state["project_id"], state["release_id"], decision)
            updates = {
                "publish_plan": {"id": plan["id"]},
                "publish_confirmation": {"id": confirmation["id"]} if confirmation else None,
                "pending_action": None,
            }
            await save_stage(conn, "publications", {**state, **updates})
            await self._register(conn, plan)
        return updates

    async def create_plan(self, project_id: str, release_id: str, decision: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """单独保存计划和确认记录。"""
        async with self.db.transaction() as conn:
            return await self._create_plan(conn, project_id, release_id, decision)

    async def _create_plan(self, conn, project_id, release_id, decision):
        mode = decision["action"]
        channels = decision["channels"]
        account_ids = decision.get("account_ids", {}) if mode == "auto" else {}
        decision_id = decision.get("decision_id")
        plan_id = stable_id("plan", decision_id) if decision_id else new_id("plan")
        cursor = await conn.execute(
            "SELECT 1 FROM releases WHERE id = %s AND project_id = %s", (release_id, project_id),
        )
        require(await cursor.fetchone() is not None, "release_not_found", "成品组合不存在", status_code=404)
        # 重放同一决定时复用原计划，已撤销的计划不能重新生效。
        cursor = await conn.execute(
            "INSERT INTO publish_plans(id, project_id, release_id, mode, channels, account_ids) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET id = EXCLUDED.id "
            "WHERE publish_plans.status = 'confirmed' "
            "RETURNING id, project_id, release_id, mode, channels, account_ids, status",
            (plan_id, project_id, release_id, mode, Jsonb(channels), Jsonb(account_ids)),
        )
        plan = await cursor.fetchone()
        require(plan and plan["project_id"] == project_id and plan["release_id"] == release_id
                and plan["mode"] == mode and plan["channels"] == channels and plan["account_ids"] == account_ids,
                "invalid_publish_plan", "发布计划已失效或与当前决定不一致")
        if mode == "manual":
            return plan, None
        cursor = await conn.execute(
            "INSERT INTO publish_confirmations(id, plan_id, project_id, release_id, operator_id) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (plan_id) DO UPDATE SET plan_id = EXCLUDED.plan_id "
            "RETURNING id, plan_id, project_id, release_id, operator_id, valid",
            (new_id("confirmation"), plan_id, project_id, release_id, decision["operator_id"]),
        )
        confirmation = await cursor.fetchone()
        require(confirmation["valid"] and confirmation["project_id"] == project_id
                and confirmation["release_id"] == release_id, "stale_publish_confirmation", "自动发布确认已失效")
        return plan, confirmation

    async def register(self, project_id: str, release_id: str, plan_state: dict[str, Any],
                       confirmation_state: dict[str, Any] | None, *, state: AgentState | None = None) -> None:
        """从已保存的发布计划恢复登记，核对计划和确认记录的有效性。"""
        async with self.db.transaction() as conn:
            confirmation_id = confirmation_state["id"] if confirmation_state else None
            cursor = await conn.execute(
                "SELECT p.*, c.id AS confirmation_id FROM publish_plans p "
                "LEFT JOIN publish_confirmations c ON c.plan_id = p.id AND c.valid AND c.id = %s "
                "AND c.project_id = p.project_id AND c.release_id = p.release_id "
                "WHERE p.id = %s AND p.project_id = %s AND p.release_id = %s AND p.status = 'confirmed' FOR UPDATE OF p",
                (confirmation_id, plan_state["id"], project_id, release_id),
            )
            plan = await cursor.fetchone()
            require(plan is not None, "invalid_publish_plan", "发布计划不存在或已失效")
            if plan["mode"] == "auto":
                require(confirmation_state is not None, "publish_confirmation_required", "自动发布缺少确认记录")
                require(plan["confirmation_id"] is not None, "stale_publish_confirmation", "自动发布确认已失效")
            if state is not None:
                await save_stage(conn, "publications", state)
            await self._register(conn, plan)

    async def _register(self, conn, plan):
        """按渠道登记发布记录和任务。重复执行时复用已有记录。"""
        project_id, release_id = plan["project_id"], plan["release_id"]
        inserted = False
        for channel in plan["channels"]:
            account_id = plan["account_ids"].get(channel)
            publication_id = new_id("publication")
            status = "pending_export" if plan["mode"] == "manual" else "queued"
            # 同一成品、渠道和账号只保留一个有效发布记录，重复请求复用它。
            cursor = await conn.execute(
                "INSERT INTO publications(id, project_id, release_id, plan_id, channel, mode, target_account_id, status) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (release_id, channel, (COALESCE(target_account_id, ''))) "
                "WHERE status NOT IN ('cancelled', 'invalidated') DO NOTHING",
                (publication_id, project_id, release_id, plan["id"], channel, plan["mode"], account_id, status),
            )
            if cursor.rowcount:
                inserted = True
                if plan["mode"] == "auto":
                    await enqueue(conn, project_id, "publication", {"publication_id": publication_id}, f"publication:{publication_id}")
        project_status = "awaiting_export" if plan["mode"] == "manual" else "publishing"
        if not inserted and await self._all_succeeded(conn, plan["id"]):
            project_status = "published"
        await set_progress(conn, project_id, "publications_registered", project_status, "completed")

    async def preview(self, release_id: str) -> dict[str, Any]:
        """读取发布组合对应的小红书和公众号成品。"""
        release = await self.get_release(release_id)
        xhs = await self.xhs.result(release["xhs_product_id"])
        wechat = await self.channel_preview(release, "wechat")
        return {**release, "xhs": xhs, "wechat": wechat}

    async def get_release(self, release_id: str) -> dict[str, Any]:
        release = await self.db.fetch_one("SELECT * FROM releases WHERE id = %s", (release_id,))
        require(release is not None, "release_not_found", "成品组合不存在", status_code=404)
        return release

    async def channel_preview(self, release: dict[str, Any], channel: str) -> dict[str, Any]:
        if channel == "xhs":
            return await self.xhs.result(release["xhs_product_id"])
        wechat = await self.wechat.result(release["wechat_product_id"])
        html_asset = next((a for a in wechat["assets"] if a["kind"] == "wechat_html"), None)
        article_html = self.storage.read_bytes(html_asset["relative_path"]).decode("utf-8") if html_asset else None
        return {**wechat, "article_html": article_html}

    async def _all_succeeded(self, conn, plan_id: str) -> bool:
        """按本次计划选中的渠道和账号汇总，包含复用的成功记录。"""
        cursor = await conn.execute(
            """
            SELECT count(*) = jsonb_array_length(plan.channels) AND bool_and(pub.status = 'succeeded') AS complete
            FROM publish_plans plan JOIN publications pub ON pub.release_id = plan.release_id
                AND plan.channels ? pub.channel
                AND pub.target_account_id IS NOT DISTINCT FROM (plan.account_ids->>pub.channel)
                AND pub.status NOT IN ('cancelled', 'invalidated')
            WHERE plan.id = %s GROUP BY plan.id
            """,
            (plan_id,),
        )
        row = await cursor.fetchone()
        return bool(row and row["complete"])

    async def mark_project_if_published(self, publication: dict[str, Any]) -> None:
        """仅在全部有效渠道成功时完成项目，避免旧回执覆盖重新预览的状态。"""
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "SELECT id FROM publish_plans WHERE release_id = %s AND status = 'confirmed'",
                (publication["release_id"],),
            )
            plan = await cursor.fetchone()
            if plan and await self._all_succeeded(conn, plan["id"]):
                await conn.execute(
                    "UPDATE projects SET status = 'published', updated_at = now() "
                    "WHERE id = %s AND current_stage = 'publications_registered'",
                    (publication["project_id"],),
                )

    async def _invalidate_plans(self, conn, project_id, release_id, *, replan_reason: str | None = None):
        """新成品使其他组合失效。主动重新预览只撤销当前组合，并取消未执行的任务。"""
        replan = replan_reason is not None
        scope = "project_id = %s AND release_id = %s" if replan else "project_id = %s AND release_id <> %s"
        reason = replan_reason if replan else "成品组合已变化"
        await conn.execute(
            "UPDATE publish_confirmations SET valid = false, invalidated_at = now(), invalidation_reason = %s "
            f"WHERE {scope} AND valid = true",
            (reason, project_id, release_id),
        )
        plans = await conn.execute(
            f"UPDATE publish_plans SET status = 'invalidated' WHERE {scope} AND status = 'confirmed'",
            (project_id, release_id),
        )
        if replan:
            require(plans.rowcount, "stale_release", "旧确认已失效，请刷新当前预览")
        error = (
            {"code": "replan_required", "message": reason} if replan
            else {"code": "stale_release", "message": "成品组合变化，旧自动发布任务已失效"}
        )
        eligible = "status IN ('queued', 'failed') AND platform_task_id IS NULL" if replan else "status = 'queued'"
        cursor = await conn.execute(
            "UPDATE publications SET status = 'invalidated', error = %s, updated_at = now() "
            f"WHERE {scope} AND mode = 'auto' AND {eligible} RETURNING id",
            (Jsonb(error), project_id, release_id),
        )
        if replan:
            invalidated = [row["id"] for row in await cursor.fetchall()]
            if invalidated:
                await conn.execute(
                    "UPDATE jobs SET status = 'cancelled', updated_at = now() WHERE job_type = 'publication' "
                    "AND payload->>'publication_id' = ANY(%s) AND status = 'queued'", (invalidated,),
                )

    async def request_replan(self, project_id: str, release_id: str, reason: str, operator_id: str) -> dict[str, Any]:
        """
        撤销当前成品组合的旧确认，取消尚未执行的自动发布任务并重新排入预览。

        Args:
            project_id: 本次创作任务的编号。
            release_id: 预览中两份渠道成品的组合编号。
            reason: 内容或账号变更的原因。
            operator_id: 由服务端确认的操作人编号。

        Returns:
            预览恢复任务编号、成品组合编号和排队状态。
        """
        require(bool(reason.strip()), "replan_reason_required", "重新预览必须说明内容或账号变化原因", status_code=422)
        async with self.db.transaction() as conn:
            cursor = await conn.execute("SELECT thread_id, status FROM workflow_runs WHERE project_id = %s FOR UPDATE", (project_id,))
            run = await cursor.fetchone()
            require(run is not None, "project_not_found", "创作任务不存在", status_code=404)
            require(run["status"] == "completed", "stale_release", "请先完成当前预览")
            cursor = await conn.execute("SELECT id FROM releases WHERE id = %s AND project_id = %s", (release_id, project_id))
            require(await cursor.fetchone() is not None, "release_not_found", "成品组合不存在", status_code=404)
            await self._invalidate_plans(conn, project_id, release_id, replan_reason=reason)
            payload = {"action": "restart_preview", "release_id": release_id, "operator_id": operator_id, "reason": reason}
            job_id = await enqueue(
                conn, project_id, "workflow", payload, f"workflow:{project_id}", thread_id=run["thread_id"],
            )
            await set_progress(conn, project_id, "reopen_preview", "queued", "queued")
            return {"job_id": job_id, "release_id": release_id, "status": "queued"}

    async def get_publication(self, publication_id: str, *, conn=None) -> dict[str, Any]:
        """读取发布记录及其来源稿件版本。写入操作在同一事务中锁定记录。"""
        query = (
            "SELECT pub.*, r.source_version_id FROM publications pub JOIN releases r ON r.id = pub.release_id "
            "WHERE pub.id = %s"
        )
        if conn is None:
            row = await self.db.fetch_one(query, (publication_id,))
        else:
            cursor = await conn.execute(query + " FOR UPDATE OF pub", (publication_id,))
            row = await cursor.fetchone()
        require(row is not None, "publication_not_found", "发布记录不存在", status_code=404)
        return row

    async def list_publications(self, project_id: str) -> list[dict[str, Any]]:
        """按时间和渠道列出项目发布记录。"""
        return await self.db.fetch_all("SELECT * FROM publications WHERE project_id = %s ORDER BY created_at, channel", (project_id,))

    async def get_asset(self, asset_id: str) -> dict[str, Any]:
        """读取文件记录，不存在时返回业务错误。"""
        row = await self.db.fetch_one("SELECT * FROM assets WHERE id = %s", (asset_id,))
        require(row is not None, "asset_not_found", "文件不存在", status_code=404)
        return row
