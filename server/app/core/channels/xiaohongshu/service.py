"""
小红书图文包制作。

先规划每张卡片的内容，再校对页码和原文摘录，最后并发渲染并保存图片。
失败页记录在 failed_pages，供后续局部重试使用。
"""

import asyncio
from typing import Any

from psycopg.types.json import Jsonb

from app.core.channels.production import load_build_context
from app.core.channels.xiaohongshu.production import prepare_cards, render_options
from app.core.errors import require
from app.core.ids import new_id
from app.core.services.manuscripts import ManuscriptService
from app.infrastructure.models import LocalLLM, OpenAICompatibleLLM
from app.infrastructure.rendering import CardRenderer, RenderError
from app.infrastructure.storage import FileStorage


def _page_error(reasons: dict[int, str]) -> dict[str, Any] | None:
    if reasons:
        return {"failed_pages": sorted(reasons), "reasons": {str(page): reason for page, reason in reasons.items()}}
    return None


class XiaohongshuService:
    def __init__(
        self, db, llm: LocalLLM | OpenAICompatibleLLM, renderer: CardRenderer,
        storage: FileStorage, manuscripts: ManuscriptService,
    ) -> None:
        """
        绑定文本模型、渲染器、持久化和稿件读取服务。

        Args:
            db: 业务数据库访问对象。
            llm: 文本模型实现，支持离线模板或外部接口。
            renderer: 使用品牌模板绘制图片的渲染器。
            storage: 本地文件存储，负责解析相对路径及读取文件。
            manuscripts: 稿件服务，按版本编号读取原稿。
        """
        self.db = db
        self.llm = llm
        self.renderer = renderer
        self.image_slots = asyncio.Semaphore(2)
        self.storage = storage
        self.manuscripts = manuscripts

    async def build(
        self,
        project_id: str,
        brief: dict[str, Any],
        approved_version_id: str,
        check_result: dict[str, Any],
        previous: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        从已审稿件生成小红书图文包。

        先验证稿件版本，随后规划卡片、并发渲染并登记素材。
        遇到失败时保留已成功的图片，下一次重试可沿用同版本的成功页。

        Args:
            project_id: 本次创作任务的编号。
            brief: 创作要求，包含物种、受众、写作要求等信息。
            approved_version_id: 已批准的稿件版本编号。
            check_result: 与稿件和资料版本对应的核查结果。
            previous: 同一已审版本上次生成的结果，供失败页重试时复用。

        Returns:
            标题、文案、标签、卡片计划、图像列表、失败页和制作状态。
        """
        latest = await load_build_context(self.db, project_id, approved_version_id, check_result, "xhs")
        if latest["id"]:
            if not previous or latest["id"] != previous.get("id"):
                previous = await self._result_from_row(latest)
            if previous["status"] == "ready":
                return previous
        manuscript = await self.manuscripts.get(approved_version_id)
        brand_id = latest["brand_id"]
        brand = {"name": latest["name"], **(latest["brand_snapshot"] or {})}
        plan, errors, reusable = await prepare_cards(self.llm, brief, manuscript, approved_version_id, previous)
        cards = plan.get("cards")
        version_no = (latest["version_no"] or 0) + 1
        product_id = new_id("xhspkg")
        await self.db.execute(
            "INSERT INTO channel_products(id, project_id, source_version_id, channel, version_no, status, content, error) "
            "VALUES (%s, %s, %s, 'xhs', %s, 'building', %s, %s)",
            (product_id, project_id, approved_version_id, version_no, Jsonb({"plan": plan}), Jsonb(_page_error(errors))),
        )

        async def save_page(page: int, card: dict[str, Any]) -> None:
            try:
                if page in reusable:
                    old = reusable[page]
                    relative, checksum = old["relative_path"], old["sha256"]
                    metadata = {**old["metadata"], "reused_from_asset_id": old["id"]}
                else:
                    async with self.image_slots:
                        content, metadata = await self.renderer.render_card(card, **options)
                    metadata.update(title=card["title"], source_excerpt=card["source_excerpt"])
                    relative = f"{brand_id}/{project_id}/{approved_version_id}/xhs/{product_id}/page-{page:02d}.png"
                    checksum = self.storage.write_bytes(relative, content)
            except (RenderError, ValueError, OSError) as exc:
                errors[page] = str(exc)
                return
            await self.db.execute(
                "INSERT INTO assets(id, project_id, source_version_id, channel, product_id, page_no, kind, relative_path, sha256, mime_type, status, metadata) "
                "VALUES (%s, %s, %s, 'xhs', %s, %s, 'xhs_image', %s, %s, 'image/png', 'ready', %s)",
                (new_id("asset"), project_id, approved_version_id, product_id, page, relative, checksum, Jsonb(metadata)),
            )

        if isinstance(cards, list):
            options = render_options(brief, brand, manuscript, check_result, len(cards))
            outcomes = await asyncio.gather(*(
                save_page(page, card) for page, card in enumerate(cards, 1) if page not in errors
            ), return_exceptions=True)
            for outcome in outcomes:
                if isinstance(outcome, BaseException):
                    raise outcome
        status = "failed" if errors else "ready"
        row = await self.db.fetch_one(
            "UPDATE channel_products SET status = %s, error = %s, updated_at = now() WHERE id = %s "
            "RETURNING id, source_version_id, version_no, status, content, error",
            (status, Jsonb(_page_error(errors)), product_id),
        )
        return await self._result_from_row(row)

    async def result(self, product_id: str) -> dict[str, Any]:
        """读取小红书成品及所有图片资源。"""
        row = await self.db.fetch_one(
            "SELECT id, source_version_id, version_no, status, content, error FROM channel_products "
            "WHERE id = %s AND channel = 'xhs'", (product_id,),
        )
        require(row is not None, "xhs_product_not_found", "小红书成品不存在", status_code=404)
        return await self._result_from_row(row)

    async def _result_from_row(self, row: dict[str, Any]) -> dict[str, Any]:
        assets = await self.db.fetch_all(
            "SELECT * FROM assets WHERE product_id = %s AND kind = 'xhs_image' ORDER BY page_no", (row["id"],),
        )
        plan = row["content"]["plan"]
        error = row["error"]
        status = row["status"]
        cards = plan.get("cards")
        if status == "building":
            status = "failed"
            reasons = {int(page): reason for page, reason in (error or {}).get("reasons", {}).items()}
            if isinstance(cards, list):
                missing = set(range(1, len(cards) + 1)) - {asset["page_no"] for asset in assets}
                for page in missing:
                    reasons.setdefault(page, "进程中断，等待局部重试")
            error = _page_error(reasons)
        return {
            "id": row["id"],
            "source_version_id": row["source_version_id"],
            "status": status,
            "version_no": row["version_no"],
            "title": plan.get("title"),
            "caption": plan.get("caption"),
            "tags": plan.get("tags"),
            "cards": cards,
            "plan": plan,
            "image_ids": [asset["id"] for asset in assets],
            "images": assets,
            "failed_pages": (error or {}).get("failed_pages", []),
            "error": error,
        }
