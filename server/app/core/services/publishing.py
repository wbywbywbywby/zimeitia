"""
发布计划、手动导出和自动发布服务。

release_id 标识两份成品的组合，publication_id 标识某个渠道的一次发布。
运营确认的内容、账号和发布方式会在后续执行前再次核对。
"""

import io
import json
import zipfile
from typing import Any
from urllib.parse import urlparse

from psycopg.types.json import Jsonb

from app.core.channels.wechat import WechatService
from app.core.channels.xiaohongshu import XiaohongshuService
from app.core.errors import DomainError, require
from app.core.ids import new_id, stable_id
from app.core.services.reviews import ReviewService
from app.infrastructure.publishers import Publisher
from app.infrastructure.storage import FileStorage


def previewed_release_id(payload, task):
    require(task["type"] == "release_preview" and payload.get("release_id") == task["target_id"],
            "stale_release", "成品组合已变化，请重新预览")
    require(payload.get("previewed") is True, "complete_preview_required", "必须先完整预览两份成品", status_code=422)
    return task["target_id"]


def validate_release(action, payload, release):
    expected = sorted([release["xhs_product_id"], release["wechat_product_id"]])
    require(sorted(payload.get("previewed_product_ids", [])) == expected,
            "complete_preview_required", "预览产物编号与当前成品组合不一致")
    channels = payload.get("channels") or []
    require(bool(channels) and set(channels) <= {"xhs", "wechat"} and len(channels) == len(set(channels)),
            "invalid_channels", "发布渠道必须包含 xhs 或 wechat 且不能重复", status_code=422)
    if action == "auto":
        require(payload.get("confirm") is True, "explicit_confirmation_required", "自动发布必须明确确认当前成品、渠道和账号")
        require(set(payload.get("account_ids") or {}) == set(channels),
                "account_confirmation_required", "每个自动发布渠道都必须明确选择目标账号")


def validate_account(channel, account, provider):
    require(account is not None, "invalid_target_account", f"{channel} 目标账号不属于当前品牌")
    require(account["authorized"] and account["provider"] == provider,
            "platform_authorization_missing", f"{channel} 目标账号未授权，可选择手动导出", status_code=422)


def snapshot_mismatch(snapshot, plan, release) -> str | None:
    """核对已确认的渠道、账号和两份成品，返回失效原因。"""
    if snapshot["channels"] != plan["channels"] or snapshot["account_ids"] != plan["account_ids"]:
        return "渠道或账号已变化，旧确认不能继续使用"
    if (snapshot["xhs_product_id"] != release["xhs_product_id"]
            or snapshot["wechat_product_id"] != release["wechat_product_id"]):
        return "成品已变化，旧确认不能继续使用"
    return None


def build_archive(preview, publication, storage: FileStorage) -> bytes:
    """
    把指定渠道的成品打成 ZIP。

    小红书包包含图片和配套文案，公众号包包含 HTML 与 Markdown。两种包都包含清单。

    Args:
        preview: 当前成品组合的完整预览，包括两渠道的内容和文件信息。
        publication: 渠道发布记录，包含平台任务号和当前状态。
        storage: 本地文件存储，负责解析相对路径及读取文件。

    Returns:
        压缩包的二进制内容，由调用方决定保存位置。
    """
    channel = publication["channel"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if channel == "xhs":
            for image in preview["xhs"]["images"]:
                archive.writestr(f"images/page-{image['page_no']:02d}.png", storage.read_bytes(image["relative_path"]))
            text = preview["xhs"]["title"] + "\n\n" + preview["xhs"]["caption"] + "\n\n" + " ".join(preview["xhs"]["tags"])
            archive.writestr("caption.txt", text)
            archive.writestr("manifest.json", json.dumps({"release_id": publication["release_id"], "product": preview["xhs"]}, ensure_ascii=False, default=str, indent=2))
        else:
            for asset in preview["wechat"]["assets"]:
                name = "article.html" if asset["kind"] == "wechat_html" else "article.md"
                archive.writestr(name, storage.read_bytes(asset["relative_path"]))
            archive.writestr("manifest.json", json.dumps({"release_id": publication["release_id"], "product_id": preview["wechat"]["product_id"]}, ensure_ascii=False, indent=2))
    return buffer.getvalue()


def validate_link(publication, url: str) -> None:
    """
    验证回填链接的 HTTPS 格式与平台域名。

    Args:
        publication: 渠道发布记录，包含平台任务号和当前状态。
        url: 运营回填的作品 HTTPS 链接。
    """
    try:
        parsed = urlparse(url)
        valid = (parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username
                 and parsed.password is None and parsed.port in (None, 443)
                 and not any(c.isspace() or c == "\\" for c in url))
    except ValueError:
        valid = False
    require(valid, "invalid_publication_url", "作品链接必须是有效 HTTPS 地址", status_code=422)
    host = (parsed.hostname or "").lower()
    allowed = ("xiaohongshu.com", "xhslink.com") if publication["channel"] == "xhs" else ("mp.weixin.qq.com",)
    require(any(host == domain or host.endswith("." + domain) for domain in allowed), "publication_channel_mismatch", "链接域名与发布渠道不匹配", status_code=422)


class PublishingService:
    def __init__(self, db, reviews: ReviewService, xhs: XiaohongshuService, wechat: WechatService, storage: FileStorage, publisher: Publisher) -> None:
        """
        组装预览、导出和平台发布所需的服务。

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
        release_id = stable_id("release", source_version_id, xhs_result["product_id"], wechat_result["product_id"])
        async with self.db.transaction() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"release:{project_id}",))
            await conn.execute(
                "INSERT INTO releases(id, project_id, source_version_id, xhs_product_id, wechat_product_id) VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (release_id, project_id, source_version_id, xhs_result["product_id"], wechat_result["product_id"]),
            )
            await conn.execute(
                "UPDATE publish_confirmations SET valid = false, invalidated_at = now(), invalidation_reason = '成品组合已变化' WHERE project_id = %s AND release_id <> %s AND valid = true",
                (project_id, release_id),
            )
            await conn.execute(
                "UPDATE publish_plans SET status = 'invalidated' WHERE project_id = %s AND release_id <> %s AND status = 'confirmed'",
                (project_id, release_id),
            )
            await conn.execute(
                "UPDATE publications SET status = 'invalidated', updated_at = now(), error = %s WHERE project_id = %s AND release_id <> %s AND mode = 'auto' AND status = 'queued'",
                (Jsonb({"code": "stale_release", "message": "成品组合变化，旧自动发布任务已失效"}), project_id, release_id),
            )
            cursor = await conn.execute("SELECT * FROM releases WHERE id = %s", (release_id,))
            release = await cursor.fetchone()
            pending = await self.reviews.create_task(project_id, "release_preview", release_id, ["manual", "auto"], {"release_id": release_id, "xhs_product_id": xhs_result["product_id"], "wechat_product_id": wechat_result["product_id"]}, conn=conn)
        return release, pending

    def validator(self, action: str, payload: dict[str, Any]):
        """构造发布决定的检查函数，包括预览和账号确认。"""
        async def validate(conn, task):
            """检查预览内容、渠道以及自动发布账号授权。"""
            release_id = previewed_release_id(payload, task)
            cursor = await conn.execute("SELECT * FROM releases WHERE id = %s", (release_id,))
            validate_release(action, payload, await cursor.fetchone())
            if action == "auto":
                brand = await conn.execute("SELECT brand_id FROM projects WHERE id = %s", (task["project_id"],))
                brand_id = (await brand.fetchone())["brand_id"]
                for channel in payload["channels"]:
                    account = await conn.execute("SELECT * FROM channel_accounts WHERE id = %s AND brand_id = %s AND channel = %s", (payload["account_ids"][channel], brand_id, channel))
                    validate_account(channel, await account.fetchone(), self.publisher.provider)
            return payload
        return validate

    async def create_plan(self, project_id: str, release_id: str, decision: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """
        保存运营选定的发布方式和渠道。自动发布额外保存成品及目标账号的确认快照。

        Args:
            project_id: 本次创作任务的编号。
            release_id: 预览中两份渠道成品的组合编号。
            decision: 人工决定，包含待办编号、操作类型及业务参数。

        Returns:
            发布计划和确认记录。手动导出时确认记录为 None。
        """
        mode = decision["action"]
        channels = decision["channels"]
        account_ids = decision.get("account_ids", {}) if mode == "auto" else {}
        plan_id = new_id("plan")
        confirmation_id = new_id("confirmation") if mode == "auto" else None
        async with self.db.transaction() as conn:
            cursor = await conn.execute("SELECT * FROM releases WHERE id = %s AND project_id = %s FOR UPDATE", (release_id, project_id))
            release = await cursor.fetchone()
            require(release is not None, "release_not_found", "成品组合不存在", status_code=404)
            for product_id in (release["xhs_product_id"], release["wechat_product_id"]):
                product = await conn.execute("SELECT status FROM channel_products WHERE id = %s", (product_id,))
                require((await product.fetchone())["status"] == "ready", "outputs_not_ready", "成品已失效，不能发布")
            plan = {"id": plan_id, "plan_id": plan_id, "project_id": project_id, "release_id": release_id, "mode": mode, "channels": channels, "account_ids": account_ids, "status": "confirmed"}
            await conn.execute(
                "INSERT INTO publish_plans(id, project_id, release_id, mode, channels, account_ids) VALUES (%s, %s, %s, %s, %s, %s)",
                (plan_id, project_id, release_id, mode, Jsonb(channels), Jsonb(account_ids)),
            )
            confirmation = None
            if mode == "auto":
                snapshot = {**plan, "xhs_product_id": release["xhs_product_id"], "wechat_product_id": release["wechat_product_id"], "previewed_product_ids": decision["previewed_product_ids"]}
                await conn.execute(
                    "INSERT INTO publish_confirmations(id, plan_id, project_id, release_id, operator_id, plan_snapshot) VALUES (%s, %s, %s, %s, %s, %s)",
                    (confirmation_id, plan_id, project_id, release_id, decision["operator_id"], Jsonb(snapshot)),
                )
                confirmation = {"id": confirmation_id, "confirmation_id": confirmation_id, "plan_id": plan_id, "release_id": release_id, "operator_id": decision["operator_id"], "valid": True, "plan_snapshot": snapshot}
        return plan, confirmation

    async def register(self, project_id: str, release_id: str, plan_state: dict[str, Any], confirmation_state: dict[str, Any] | None) -> None:
        """
        按计划登记各渠道的发布记录。

        自动发布先核验确认快照，再把发布记录和后台任务放在同一事务。
        手动发布只登记待导出的记录。

        Args:
            project_id: 本次创作任务的编号。
            release_id: 预览中两份渠道成品的组合编号。
            plan_state: 工作流保存的发布计划引用。
            confirmation_state: 自动发布的确认记录，手动导出时为空。
        """
        async with self.db.transaction() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"register:{release_id}",))
            cursor = await conn.execute("SELECT * FROM publish_plans WHERE id = %s AND project_id = %s AND release_id = %s FOR UPDATE", (plan_state["id"], project_id, release_id))
            plan = await cursor.fetchone()
            require(plan is not None and plan["status"] == "confirmed", "invalid_publish_plan", "发布计划不存在或已失效")
            if plan["mode"] == "auto":
                # 记录确认时看到的内容和账号，执行发布前再对照，防止旧确认发出新内容。
                require(confirmation_state is not None, "publish_confirmation_required", "自动发布缺少确认记录")
                cursor = await conn.execute("SELECT * FROM publish_confirmations WHERE id = %s AND plan_id = %s AND valid = true", (confirmation_state["id"], plan["id"]))
                confirmation = await cursor.fetchone()
                require(confirmation is not None, "stale_publish_confirmation", "自动发布确认已失效")
                snapshot = confirmation["plan_snapshot"]
                cursor = await conn.execute("SELECT xhs_product_id, wechat_product_id FROM releases WHERE id = %s", (release_id,))
                current = await cursor.fetchone()
                mismatch = snapshot_mismatch(snapshot, plan, current)
                if mismatch:
                    raise DomainError("stale_publish_confirmation", mismatch)
            for channel in plan["channels"]:
                account_id = plan["account_ids"].get(channel)
                cursor = await conn.execute(
                    "SELECT id FROM publications WHERE release_id = %s AND channel = %s AND COALESCE(target_account_id, '') = %s AND status NOT IN ('cancelled', 'invalidated')",
                    (release_id, channel, account_id or ""),
                )
                existing = await cursor.fetchone()
                if existing:
                    # 同一成品、渠道和账号只保留一个有效发布记录，重复请求复用它。
                    continue
                publication_id = new_id("publication")
                status = "pending_export" if plan["mode"] == "manual" else "queued"
                await conn.execute(
                    "INSERT INTO publications(id, project_id, release_id, plan_id, channel, mode, target_account_id, status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (publication_id, project_id, release_id, plan["id"], channel, plan["mode"], account_id, status),
                )
                if plan["mode"] == "auto":
                    await conn.execute(
                        "INSERT INTO jobs(id, project_id, job_type, payload, dedupe_key) VALUES (%s, %s, 'publication', %s, %s)",
                        (new_id("job"), project_id, Jsonb({"publication_id": publication_id}), f"publication:{publication_id}"),
                    )
            project_status = "awaiting_export" if plan["mode"] == "manual" else "publishing"
            if await self._all_succeeded(conn, plan["id"]):
                project_status = "published"
            await conn.execute("UPDATE projects SET status = %s, current_stage = 'publications_registered', updated_at = now() WHERE id = %s", (project_status, project_id))
            await conn.execute("UPDATE workflow_runs SET status = 'completed', updated_at = now() WHERE project_id = %s", (project_id,))

    async def preview(self, release_id: str) -> dict[str, Any]:
        """读取发布组合对应的小红书和公众号成品。"""
        release = await self.db.fetch_one("SELECT * FROM releases WHERE id = %s", (release_id,))
        require(release is not None, "release_not_found", "成品组合不存在", status_code=404)
        xhs = await self.xhs.result(release["xhs_product_id"])
        wechat = await self.wechat.result(release["wechat_product_id"])
        html_asset = next((a for a in wechat["assets"] if a["kind"] == "wechat_html"), None)
        article_html = self.storage.read_bytes(html_asset["relative_path"]).decode("utf-8") if html_asset else None
        return {**release, "xhs": xhs, "wechat": {**wechat, "article_html": article_html}}

    async def export(self, publication_id: str, operator_id: str) -> dict[str, Any]:
        """
        为手动发布生成 ZIP。平台授权不足时也可以走手动导出。

        Args:
            publication_id: 单个渠道的发布记录编号。
            operator_id: 由服务端确认的操作人编号。

        Returns:
            文件信息及是否复用已有导出包，下载地址由 API 层补充。
        """
        publication = await self.get_publication(publication_id)
        permission_fallback = publication["mode"] == "auto" and publication["status"] == "failed" and not publication["platform_task_id"] and (publication["error"] or {}).get("code") in {"platform_authorization_missing", "platform_permission_denied"}
        require(publication["status"] in {"pending_export", "awaiting_backfill"} or permission_fallback, "export_not_allowed", "当前发布状态不允许手动导出")
        if publication["export_asset_id"]:
            asset = await self.get_asset(publication["export_asset_id"])
            return {"publication_id": publication_id, "asset": asset, "duplicate": True}
        preview = await self.preview(publication["release_id"])
        channel = publication["channel"]
        archive_bytes = build_archive(preview, publication, self.storage)
        relative = f"exports/{publication['project_id']}/{publication_id}-{channel}.zip"
        asset_id = new_id("asset")
        async with self.db.transaction() as conn:
            cursor = await conn.execute("SELECT export_asset_id, status FROM publications WHERE id = %s FOR UPDATE", (publication_id,))
            locked = await cursor.fetchone()
            # 在锁内再次检查导出记录，处理两次点击同时到达的情况。
            require(locked, "publication_not_found", "发布记录已失效，请刷新项目", status_code=404)
            if locked["export_asset_id"]:
                cursor = await conn.execute("SELECT * FROM assets WHERE id = %s", (locked["export_asset_id"],))
                return {"publication_id": publication_id, "asset": await cursor.fetchone(), "duplicate": True, "status": locked["status"]}
            require(locked["status"] == publication["status"], "export_state_changed", "发布状态已变化，请重新查询")
            checksum = self.storage.write_bytes(relative, archive_bytes)
            await conn.execute(
                "INSERT INTO assets(id, project_id, source_version_id, channel, kind, relative_path, sha256, mime_type, metadata) VALUES (%s, %s, %s, %s, 'export', %s, %s, 'application/zip', %s)",
                (asset_id, publication["project_id"], publication["source_version_id"], channel, relative, checksum, Jsonb({"publication_id": publication_id})),
            )
            await conn.execute(
                "UPDATE publications SET status = 'awaiting_backfill', mode = CASE WHEN %s THEN 'manual' ELSE mode END, export_asset_id = %s, exported_by = %s, exported_at = now(), updated_at = now() WHERE id = %s",
                (permission_fallback, asset_id, operator_id, publication_id),
            )
        asset = await self.get_asset(asset_id)
        return {"publication_id": publication_id, "asset": asset, "duplicate": False, "status": "awaiting_backfill"}

    async def backfill(self, publication_id: str, url: str, operator_id: str) -> dict[str, Any]:
        """保存或修正手动发布链接，重复提交同一地址时保留原回执。"""
        url = url.strip()
        async with self.db.transaction() as conn:
            cursor = await conn.execute("SELECT * FROM publications WHERE id = %s FOR UPDATE", (publication_id,))
            publication = await cursor.fetchone()
            require(publication is not None, "publication_not_found", "发布记录不存在", status_code=404)
            require(publication["mode"] == "manual" and publication["status"] in {"awaiting_backfill", "succeeded"},
                    "backfill_not_allowed", "手动导出后才可回填链接")
            validate_link(publication, url)
            if publication["manual_url"] != url:
                await conn.execute(
                    "UPDATE publications SET status = 'succeeded', manual_url = %s, backfilled_by = %s, "
                    "backfilled_at = now(), receipt = %s, updated_at = now() WHERE id = %s",
                    (url, operator_id, Jsonb({"method": "manual_backfill", "verified_by": operator_id}), publication_id),
                )
        return await self._updated_publication(publication_id)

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

    async def _updated_publication(self, publication_id: str) -> dict[str, Any]:
        """仅在全部有效渠道成功时完成项目，避免旧回执覆盖重新预览的状态。"""
        publication = await self.get_publication(publication_id)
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
        return publication

    async def execute(self, publication_id: str) -> dict[str, Any]:
        """
        执行单个渠道的自动发布。

        核对发布计划和账号授权，再尝试领取发送权。
        已有平台编号或结果待核实时改为查询回执。

        Args:
            publication_id: 单个渠道的发布记录编号。

        Returns:
            当前发布记录，包含处理状态、回执或错误说明。
        """
        publication = await self.get_publication(publication_id)
        require(publication["mode"] == "auto", "not_auto_publication", "该记录不是自动发布任务")
        if publication["status"] in {"succeeded", "invalidated", "cancelled"}:
            return publication
        if publication.get("platform_task_id") or publication["status"] in {"processing", "result_unknown"}:
            # 平台可能已收到请求但本地没拿到答复，先查询回执，避免重复发内容。
            return await self._receipt(publication)
        plan = await self.db.fetch_one("SELECT * FROM publish_plans WHERE id = %s", (publication["plan_id"],))
        confirmation = await self.db.fetch_one("SELECT * FROM publish_confirmations WHERE plan_id = %s AND valid = true", (plan["id"],))
        if plan["status"] != "confirmed" or not confirmation:
            await self.db.execute("UPDATE publications SET status = 'invalidated', error = %s, updated_at = now() WHERE id = %s AND status = 'queued'", (Jsonb({"code": "validation_failed", "message": "计划或确认已失效"}), publication_id))
            return await self.get_publication(publication_id)

        snapshot = confirmation["plan_snapshot"]
        channel = publication["channel"]
        account_id = publication["target_account_id"]
        account = await self.db.fetch_one(
            "SELECT a.* FROM channel_accounts a JOIN projects p ON p.brand_id = a.brand_id "
            "WHERE p.id = %s AND a.id = %s AND a.channel = %s",
            (publication["project_id"], account_id, channel),
        )
        preview = await self.preview(publication["release_id"])
        if (
            snapshot_mismatch(snapshot, plan, preview)
            or channel not in snapshot["channels"]
            or not account_id or snapshot["account_ids"].get(channel) != account_id
            or not account
        ):
            await self.db.execute(
                "UPDATE publications SET status = 'invalidated', error = %s, updated_at = now() "
                "WHERE id = %s AND status = 'queued'",
                (Jsonb({"code": "stale_confirmation", "message": "成品、渠道或目标账号已变化，旧确认已失效"}), publication_id),
            )
            return await self.get_publication(publication_id)
        if not account["authorized"] or account["provider"] != self.publisher.provider:
            await self.db.execute(
                "UPDATE publications SET status = 'failed', error = %s, updated_at = now() WHERE id = %s AND status = 'queued'",
                (Jsonb({"code": "platform_authorization_missing", "message": "目标账号授权已失效，可选择手动导出"}), publication_id),
            )
            return await self.get_publication(publication_id)

        # 原子领取已核对的目标，避免并发修改或重复执行把内容发到其他账号。
        claimed = await self.db.fetch_one(
            "UPDATE publications SET status = 'processing', attempts = attempts + 1, updated_at = now() "
            "WHERE id = %s AND status = 'queued' AND channel = %s AND target_account_id = %s "
            "AND plan_id = %s AND release_id = %s RETURNING *",
            (publication_id, channel, account_id, plan["id"], publication["release_id"]),
        )
        if not claimed:
            return await self.get_publication(publication_id)
        publication = {**claimed, "source_version_id": preview["source_version_id"]}
        content = preview[channel]
        try:
            submitted = await self.publisher.submit(publication["channel"], publication, content)
            # 平台响应缺少编号时无法确认是否已受理，保留回执并标记为待核实。
            if not submitted.get("platform_task_id"):
                await self.db.execute("UPDATE publications SET status = 'result_unknown', receipt = %s WHERE id = %s", (Jsonb(submitted.get("receipt")), publication_id))
                return await self.get_publication(publication_id)
            await self.db.execute(
                "UPDATE publications SET platform_task_id = %s, status = 'processing', receipt = %s, updated_at = now() WHERE id = %s",
                (submitted["platform_task_id"], Jsonb(submitted.get("receipt")), publication_id),
            )
        except DomainError as exc:
            await self.db.execute("UPDATE publications SET status = 'failed', error = %s, updated_at = now() WHERE id = %s", (Jsonb({"code": exc.code, "message": exc.message}), publication_id))
            return await self.get_publication(publication_id)
        except Exception as exc:
            await self.db.execute("UPDATE publications SET status = 'result_unknown', error = %s, updated_at = now() WHERE id = %s", (Jsonb({"code": "submit_result_unknown", "message": str(exc)}), publication_id))
            return await self.get_publication(publication_id)
        return await self._receipt(await self.get_publication(publication_id))

    async def _receipt(self, publication: dict[str, Any]) -> dict[str, Any]:
        """查询平台回执并更新本地发布状态。"""
        try:
            result = await self.publisher.receipt(publication["channel"], publication)
            status = result["status"] if result["status"] in {"processing", "succeeded", "failed", "result_unknown"} else "result_unknown"
            await self.db.execute(
                "UPDATE publications SET status = %s, platform_task_id = COALESCE(%s, platform_task_id), receipt = %s, error = %s, updated_at = now() WHERE id = %s AND status IN ('processing', 'result_unknown')",
                (status, result.get("platform_task_id"), Jsonb(result.get("receipt")), Jsonb({"message": "平台结果待核实，禁止直接重复发送"} if status == "result_unknown" else None), publication["id"]),
            )
        except Exception as exc:
            await self.db.execute("UPDATE publications SET status = 'result_unknown', error = %s, updated_at = now() WHERE id = %s AND status IN ('processing', 'result_unknown')", (Jsonb({"code": "receipt_check_failed", "message": str(exc)}), publication["id"]))
        return await self._updated_publication(publication["id"])

    async def refresh_receipt(self, publication_id: str) -> dict[str, Any]:
        """仅对进行中或结果未知的任务刷新平台回执。"""
        publication = await self.get_publication(publication_id)
        if publication["mode"] == "auto" and publication["status"] in {"processing", "result_unknown"}:
            return await self._receipt(publication)
        return publication

    async def retry_publication(self, publication_id: str) -> dict[str, Any]:
        """
        为明确失败且没有平台任务编号的自动发布重新排队。

        Args:
            publication_id: 单个渠道的发布记录编号。

        Returns:
            发布编号、重试任务编号和排队状态。
        """
        async with self.db.transaction() as conn:
            cursor = await conn.execute("SELECT * FROM publications WHERE id = %s FOR UPDATE", (publication_id,))
            publication = await cursor.fetchone()
            require(publication is not None, "publication_not_found", "发布记录不存在", status_code=404)
            require(publication["mode"] == "auto" and publication["status"] == "failed", "publication_retry_not_allowed", "只有明确失败且未获平台受理的渠道可以重试")
            # 有平台任务编号代表平台可能已经接收，不能把它当普通失败重新发送。
            require(not publication["platform_task_id"], "receipt_check_required", "平台已受理或结果未知，必须先核对回执，不能重新发送")
            plan = await conn.execute("SELECT status FROM publish_plans WHERE id = %s", (publication["plan_id"],))
            require((await plan.fetchone())["status"] == "confirmed", "invalid_publish_plan", "旧发布计划已失效，请重新预览")
            await conn.execute("UPDATE publications SET status = 'queued', error = NULL, updated_at = now() WHERE id = %s", (publication_id,))
            job_id = new_id("job")
            await conn.execute(
                "INSERT INTO jobs(id, project_id, job_type, payload, dedupe_key) VALUES (%s, %s, 'publication', %s, %s)",
                (job_id, publication["project_id"], Jsonb({"publication_id": publication_id}), f"publication:{publication_id}"),
            )
            return {"publication_id": publication_id, "job_id": job_id, "status": "queued"}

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
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (run["thread_id"],))
            cursor = await conn.execute("SELECT id FROM releases WHERE id = %s AND project_id = %s", (release_id, project_id))
            require(await cursor.fetchone() is not None, "release_not_found", "成品组合不存在", status_code=404)
            await conn.execute(
                "UPDATE publish_confirmations SET valid = false, invalidated_at = now(), invalidation_reason = %s WHERE project_id = %s AND release_id = %s AND valid = true",
                (reason, project_id, release_id),
            )
            plans = await conn.execute("UPDATE publish_plans SET status = 'invalidated' WHERE project_id = %s AND release_id = %s AND status = 'confirmed'", (project_id, release_id))
            require(plans.rowcount, "stale_release", "旧确认已失效，请刷新当前预览")
            cursor = await conn.execute(
                "UPDATE publications SET status = 'invalidated', error = %s, updated_at = now() "
                "WHERE project_id = %s AND release_id = %s AND mode = 'auto' "
                "AND status IN ('queued', 'failed') AND platform_task_id IS NULL RETURNING id",
                (Jsonb({"code": "replan_required", "message": reason}), project_id, release_id),
            )
            invalidated = await cursor.fetchall()
            for publication in invalidated:
                await conn.execute("UPDATE jobs SET status = 'cancelled', updated_at = now() WHERE job_type = 'publication' AND payload->>'publication_id' = %s AND status = 'queued'", (publication["id"],))
            job_id = new_id("job")
            await conn.execute(
                "INSERT INTO jobs(id, project_id, thread_id, job_type, payload, dedupe_key) VALUES (%s, %s, %s, 'workflow', %s, %s)",
                (job_id, project_id, run["thread_id"], Jsonb({"action": "restart_preview", "release_id": release_id, "operator_id": operator_id, "reason": reason}), f"workflow:{project_id}"),
            )
            await conn.execute("UPDATE projects SET status = 'queued', current_stage = 'reopen_preview', updated_at = now() WHERE id = %s", (project_id,))
            await conn.execute("UPDATE workflow_runs SET status = 'queued', updated_at = now() WHERE project_id = %s", (project_id,))
            return {"job_id": job_id, "release_id": release_id, "status": "queued"}

    async def get_publication(self, publication_id: str) -> dict[str, Any]:
        """读取发布记录及其来源稿件版本。"""
        row = await self.db.fetch_one(
            "SELECT pub.*, r.source_version_id FROM publications pub JOIN releases r ON r.id = pub.release_id WHERE pub.id = %s", (publication_id,)
        )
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
