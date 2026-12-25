"""
小红书图文包制作。

先规划每张卡片的内容，再校对页码和原文摘录，最后逐页渲染并保存图片。
失败页记录在 failed_pages，供后续局部重试使用。
"""

from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import require
from app.core.ids import new_id
from app.core.services.base import BaseService
from app.core.services.manuscripts import ManuscriptService
from app.infrastructure.models import LLM
from app.infrastructure.rendering import CardRenderer
from app.infrastructure.storage import FileStorage


class XiaohongshuService(BaseService):
    def __init__(self, db, llm: LLM, renderer: CardRenderer, storage: FileStorage, manuscripts: ManuscriptService) -> None:
        """
        绑定文本模型、渲染器、持久化和稿件读取服务。

        Args:
            db: 业务数据库访问对象。
            llm: 文本模型实现，支持离线模板或外部接口。
            renderer: 使用品牌模板绘制图片的渲染器。
            storage: 本地文件存储，负责解析相对路径及读取文件。
            manuscripts: 稿件服务，按版本编号读取原稿。
        """
        super().__init__(db)
        self.llm = llm
        self.renderer = renderer
        self.storage = storage
        self.manuscripts = manuscripts

    async def build(
        self,
        project_id: str,
        brand_id: str,
        brief: dict[str, Any],
        approved_version_id: str,
        check_result: dict[str, Any],
        previous: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        从已审稿件生成小红书图文包。

        先验证稿件版本，随后规划卡片、逐页渲染并登记素材。
        遇到失败时保留已成功的图片，下一次重试可沿用同版本的成功页。

        Args:
            project_id: 本次创作任务的编号。
            brand_id: 品牌编号。
            brief: 创作要求，包含栏目、物种、受众、写作要求等信息。
            approved_version_id: 已批准的稿件版本编号。
            check_result: 与稿件和资料版本对应的核查结果。
            previous: 同一已审版本上次生成的结果，供失败页重试时复用。

        Returns:
            标题、文案、标签、卡片计划、图像列表、失败页和制作状态。
        """
        require(check_result.get("draft_version_id") == approved_version_id and check_result.get("passed") is True, "unapproved_source", "小红书成品只能读取核查通过的已审版本")
        manuscript = await self.manuscripts.get(approved_version_id)
        if previous is None:
            latest = await self.db.fetch_one(
                "SELECT * FROM channel_products WHERE project_id = %s AND source_version_id = %s AND channel = 'xhs' ORDER BY version_no DESC LIMIT 1",
                (project_id, approved_version_id),
            )
            if latest:
                previous = await self.result(latest["id"])
                if previous["status"] == "ready":
                    return previous
        plan = previous.get("plan") if previous else None
        failed = set(previous.get("failed_pages", [])) if previous else set()
        # 再次请求卡片规划，同页码的成功卡片继续沿用旧内容。
        if plan and failed:
            fresh = await self.llm.plan_xhs(brief, manuscript)
            old_cards = plan.get("cards", [])
            good = {card.get("page"): card for card in old_cards if card.get("page") not in failed}
            plan = {**plan, "cards": [good.get(card.get("page"), card) for card in fresh.get("cards", [])]}
        if not plan:
            plan = await self.llm.plan_xhs(brief, manuscript)
        cards = plan.get("cards", [])
        failed_pages = self._validate_plan(cards, manuscript)
        version_row = await self.db.fetch_one(
            "SELECT COALESCE(MAX(version_no), 0) + 1 AS n FROM channel_products WHERE project_id = %s AND source_version_id = %s AND channel = 'xhs'",
            (project_id, approved_version_id),
        )
        version_no = version_row["n"]
        product_id = new_id("xhspkg")
        await self.db.execute(
            "INSERT INTO channel_products(id, project_id, source_version_id, channel, version_no, status, content, error) "
            "VALUES (%s, %s, %s, 'xhs', %s, 'building', %s, %s)",
            (product_id, project_id, approved_version_id, version_no, Jsonb({"plan": plan}), Jsonb({"failed_pages": sorted(failed_pages)} if failed_pages else None)),
        )
        reusable: dict[int, dict[str, Any]] = {}
        if previous and previous.get("product_id"):
            old_assets = await self.db.fetch_all(
                "SELECT * FROM assets WHERE product_id = %s AND kind = 'xhs_image' AND status = 'ready'", (previous["product_id"],)
            )
            reusable = {asset["page_no"]: asset for asset in old_assets}
        errors = {int(page): "摘要卡规划或校验失败" for page in failed_pages}
        for card in cards:
            page = int(card.get("page", 0))
            # 新成品记录引用旧图片路径和校验值，避免重复渲染。
            if page in reusable and page not in errors and page not in failed:
                old = reusable[page]
                await self.db.execute(
                    "INSERT INTO assets(id, project_id, source_version_id, channel, product_id, page_no, kind, relative_path, sha256, mime_type, status, metadata) "
                    "VALUES (%s, %s, %s, 'xhs', %s, %s, 'xhs_image', %s, %s, 'image/png', 'ready', %s)",
                    (new_id("asset"), project_id, approved_version_id, product_id, page, old["relative_path"], old["sha256"], Jsonb({**old["metadata"], "reused_from_asset_id": old["id"]})),
                )
                continue
            if page in errors:
                continue
            try:
                content, metadata = self.renderer.render(card)
                relative = f"{brand_id}/{project_id}/{approved_version_id}/xhs/{product_id}/page-{page:02d}.png"
                checksum = self.storage.write_bytes(relative, content)
                await self.db.execute(
                    "INSERT INTO assets(id, project_id, source_version_id, channel, product_id, page_no, kind, relative_path, sha256, mime_type, status, metadata) "
                    "VALUES (%s, %s, %s, 'xhs', %s, %s, 'xhs_image', %s, %s, 'image/png', 'ready', %s)",
                    (new_id("asset"), project_id, approved_version_id, product_id, page, relative, checksum, Jsonb({**metadata, "title": card["title"], "source_excerpt": card["source_excerpt"]})),
                )
            except Exception as exc:
                errors[page] = str(exc)
        assets = await self.db.fetch_all("SELECT * FROM assets WHERE product_id = %s AND kind = 'xhs_image' ORDER BY page_no", (product_id,))
        ready_pages = {asset["page_no"] for asset in assets}
        for card in cards:
            page = int(card.get("page", 0))
            if page not in ready_pages and page not in errors:
                errors[page] = "图片未生成"
        for asset in assets:
            if asset["metadata"].get("text_overflow"):
                errors[asset["page_no"]] = "文字溢出"
        medical = any(claim.get("risk") == "medical" for claim in manuscript["claims"])
        if medical and not any("不能替代专业兽医诊疗" in card.get("text", "") for card in cards):
            errors[cards[-1]["page"] if cards else 1] = "摘要卡缺少兽医诊疗边界提示"
        status = "ready" if not errors and 3 <= len(assets) <= 5 else "failed"
        error = {"failed_pages": sorted(errors), "reasons": {str(k): v for k, v in errors.items()}} if errors else None
        await self.db.execute(
            "UPDATE channel_products SET status = %s, error = %s, updated_at = now() WHERE id = %s",
            (status, Jsonb(error), product_id),
        )
        return await self.result(product_id)

    @staticmethod
    def _validate_plan(cards: list[dict[str, Any]], manuscript: dict[str, Any]) -> set[int]:
        """
        检查页数、顺序、封面、必要字段及摘录是否来自原稿。

        Args:
            cards: 按页码排列的卡片计划。
            manuscript: 当前稿件，包含标题、正文和主张。

        Returns:
            需要修复的页码集合，空集合表示计划通过。
        """
        errors: set[int] = set()
        pages = [card.get("page") for card in cards]
        if not 3 <= len(cards) <= 5 or pages != list(range(1, len(cards) + 1)):
            return {int(page) for page in pages if isinstance(page, int)} or {1}
        if cards[0].get("kind") != "cover":
            errors.add(1)
        for card in cards:
            page = int(card["page"])
            if not card.get("title") or not card.get("text") or not card.get("source_excerpt"):
                errors.add(page)
            elif card["source_excerpt"] not in manuscript["body"]:
                errors.add(page)
        return errors

    async def result(self, product_id: str) -> dict[str, Any]:
        """读取小红书成品及所有图片资源。"""
        row = await self.db.fetch_one("SELECT * FROM channel_products WHERE id = %s AND channel = 'xhs'", (product_id,))
        require(row is not None, "xhs_product_not_found", "小红书成品不存在", status_code=404)
        assets = await self.db.fetch_all("SELECT * FROM assets WHERE product_id = %s AND kind = 'xhs_image' ORDER BY page_no", (product_id,))
        plan = row["content"]["plan"]
        error = row["error"]
        status = row["status"]
        if status == "building":
            status = "failed"
            missing = sorted(set(range(1, len(plan["cards"]) + 1)) - {a["page_no"] for a in assets})
            error = {"failed_pages": missing, "reasons": {str(p): "进程中断，等待局部重试" for p in missing}}
        return {
            "product_id": product_id,
            "package_version_id": product_id,
            "source_version_id": row["source_version_id"],
            "status": status,
            "version_no": row["version_no"],
            "title": plan["title"],
            "caption": plan["caption"],
            "tags": plan["tags"],
            "cards": plan["cards"],
            "plan": plan,
            "image_ids": [asset["id"] for asset in assets],
            "images": assets,
            "failed_pages": (error or {}).get("failed_pages", []),
            "error": error,
        }
