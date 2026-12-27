"""
项目、品牌及进度查询服务。

一次创作对应一个项目和一条工作流线程。项目可以引用已有品牌，并保存创建时的配置快照。
"""

from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import DomainError, require
from app.core.ids import new_id


class ProjectService:
    def __init__(self, db, publisher_provider: str = "test"):
        """
        保存数据库连接和发布模式。

        Args:
            db: 业务数据库访问对象。
            publisher_provider: 发布器类型，决定新品牌是否初始化测试账号。
        """
        self.db = db
        self.publisher_provider = publisher_provider

    async def list_projects(self, brand_id: str | None, status: str | None, limit: int) -> list[dict[str, Any]]:
        """按可选品牌和状态筛选最近更新的项目，每个项目只返回一个摘要。"""
        return await self.db.fetch_all(
            """
            SELECT p.id, p.brand_id, b.name AS brand_name, p.status, p.current_stage,
                   p.created_at, p.updated_at,
                   COALESCE(m.title, p.brief->>'requirements', b.name) AS title,
                   t.type AS pending_action
            FROM projects p JOIN brands b ON b.id = p.brand_id
            LEFT JOIN LATERAL (
                SELECT title FROM manuscript_versions WHERE project_id = p.id ORDER BY version_no DESC LIMIT 1
            ) m ON true
            LEFT JOIN LATERAL (
                SELECT type FROM review_tasks WHERE project_id = p.id AND status = 'pending'
                ORDER BY created_at DESC, id DESC LIMIT 1
            ) t ON true
            WHERE (%s::text IS NULL OR p.brand_id = %s)
              AND (%s::text IS NULL OR p.status = %s)
            ORDER BY p.updated_at DESC, p.id DESC
            LIMIT %s
            """,
            (brand_id, brand_id, status, status, limit),
        )

    async def list_brands(self) -> list[dict[str, Any]]:
        """按名称和编号列出所有品牌。"""
        return await self.db.fetch_all("SELECT id, name FROM brands ORDER BY name, id")

    async def create(self, brief: dict[str, Any], brand_name: str, brand_id: str | None = None) -> dict[str, Any]:
        """
        创建创作项目，登记工作流和第一条后台任务。

        指定品牌编号时复用已有品牌。新建品牌且使用测试发布器时添加两个测试账号。

        Args:
            brief: 创作要求，包含物种、受众、写作要求等信息。
            brand_name: 新品牌的名称。
            brand_id: 品牌编号。

        Returns:
            品牌、项目、线程及启动任务编号，初始状态为 queued。
        """
        project_id = new_id("proj")
        new_brand = brand_id is None
        # 可选的已有品牌编号，省略时创建新品牌。
        brand_id = brand_id or new_id("brand")
        thread_id = new_id("thread")
        brand_config = {
            "name": brand_name,
            "version": brief["brand_config_version"],
            "tone": brief.get("tone", "温和、清楚、不制造焦虑"),
        }
        if brief.get("pet_appearance"):
            brand_config["pet_appearances"] = {brief["species"]: brief["pet_appearance"]}
        async with self.db.transaction() as conn:
            # 项目、工作流检查点和第一条后台任务放进同一个事务，避免只创建一半。
            if not new_brand:
                existing = await conn.execute("SELECT id, config FROM brands WHERE id = %s", (brand_id,))
                existing_brand = await existing.fetchone()
                if not existing_brand:
                    raise DomainError("brand_not_found", "品牌不存在", status_code=404)
                brand_config = {**existing_brand["config"], "version": brief["brand_config_version"], "tone": brief.get("tone", existing_brand["config"].get("tone"))}
            else:
                await conn.execute("INSERT INTO brands(id, name, config) VALUES (%s, %s, %s)", (brand_id, brand_name, Jsonb(brand_config)))
            await conn.execute(
                "INSERT INTO projects(id, brand_id, brief, brand_snapshot, status, current_stage) VALUES (%s, %s, %s, %s, 'queued', 'created')",
                (project_id, brand_id, Jsonb(brief), Jsonb(brand_config)),
            )
            await conn.execute(
                "INSERT INTO workflow_runs(project_id, thread_id, status) VALUES (%s, %s, 'queued')",
                (project_id, thread_id),
            )
            job_id = await self.enqueue_start(conn, project_id, thread_id)
            for channel, name in (("xhs", "小红书测试账号"), ("wechat", "微信公众号测试账号")) if new_brand and self.publisher_provider == "test" else ():
                await conn.execute(
                    "INSERT INTO channel_accounts(id, brand_id, channel, name, authorized, provider) VALUES (%s, %s, %s, %s, true, 'test')",
                    (new_id("account"), brand_id, channel, name),
                )
        return {"brand_id": brand_id, "project_id": project_id, "thread_id": thread_id, "job_id": job_id, "status": "queued"}

    async def enqueue_start(self, conn, project_id, thread_id, state=None):
        job_id = new_id("job")
        payload = {"action": "start"}
        if state:
            payload["state"] = state
        await conn.execute(
            "INSERT INTO jobs(id, project_id, thread_id, job_type, payload, dedupe_key) VALUES (%s, %s, %s, 'workflow', %s, %s)",
            (job_id, project_id, thread_id, Jsonb(payload), f"workflow:{project_id}"),
        )
        return job_id

    async def edit_brief(self, project_id, thread_id, brief):
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "UPDATE workflow_runs SET status = 'queued', updated_at = now() "
                "WHERE project_id = %s AND thread_id = %s AND status = 'editing'", (project_id, thread_id),
            )
            require(cursor.rowcount, "stale_brief", "创作要求已变化，请刷新页面")
            await conn.execute(
                "UPDATE projects SET brief = %s, brand_snapshot = brand_snapshot || %s, "
                "status = 'queued', current_stage = 'created', updated_at = now() WHERE id = %s",
                (Jsonb(brief), Jsonb({"tone": brief["tone"], "version": brief["brand_config_version"]}), project_id),
            )
            job_id = await self.enqueue_start(conn, project_id, thread_id)
        return {"job_id": job_id, "status": "queued"}

    async def mark_stage(self, project_id: str, stage: str, status: str = "running") -> None:
        """更新项目当前执行到的步骤。"""
        await self.db.execute(
            "UPDATE projects SET status = %s, current_stage = %s, updated_at = now() WHERE id = %s",
            (status, stage, project_id),
        )
        await self.db.execute(
            "UPDATE workflow_runs SET status = %s, updated_at = now() WHERE project_id = %s",
            (status, project_id),
        )

    async def get(self, project_id: str) -> dict[str, Any]:
        """
        组合项目状态、当前待办、最新稿件和成品预览信息。

        Args:
            project_id: 本次创作任务的编号。

        Returns:
            用于进度查询的项目字典，包括当前可执行的操作。
        """
        project = await self.db.fetch_one(
            "SELECT p.*, b.name AS brand_name, w.thread_id, w.status AS workflow_status, w.last_error, w.node_stats, w.stream_text "
            "FROM projects p JOIN brands b ON b.id = p.brand_id JOIN workflow_runs w ON w.project_id = p.id WHERE p.id = %s",
            (project_id,),
        )
        if not project:
            raise DomainError("project_not_found", "创作任务不存在", status_code=404)
        pending = await self.db.fetch_one(
            "SELECT * FROM review_tasks WHERE project_id = %s AND status = 'pending' ORDER BY created_at DESC LIMIT 1",
            (project_id,),
        )
        manuscript = await self.db.fetch_one(
            "SELECT id, version_no, parent_id, source_set_id, title, status, check_result, created_at "
            "FROM manuscript_versions WHERE project_id = %s ORDER BY version_no DESC LIMIT 1",
            (project_id,),
        )
        release = await self.db.fetch_one(
            "SELECT * FROM releases WHERE project_id = %s ORDER BY created_at DESC LIMIT 1", (project_id,)
        )
        stages = await self.db.fetch_all(
            "SELECT stage FROM workflow_stages WHERE project_id = %s "
            "AND state->'publish_confirmation'->>'id' IS NULL", (project_id,),
        )
        return {
            **project,
            "rollback_stages": ["brief", *(row["stage"] for row in stages)],
            "pending_action": pending,
            "allowed_actions": pending["allowed_actions"] if pending else [],
            "latest_manuscript": manuscript,
            "latest_release": release,
        }

    async def get_job(self, job_id: str):
        """读取指定后台任务的状态。"""
        return await self.db.fetch_one("SELECT * FROM jobs WHERE id = %s", (job_id,))

    async def get_brand_id(self, project_id: str) -> str:
        """读取项目所属品牌编号。"""
        row = await self.db.fetch_one("SELECT brand_id FROM projects WHERE id = %s", (project_id,))
        return row["brand_id"]

    async def list_accounts(self, project_id: str, channel: str | None = None) -> list[dict[str, Any]]:
        """列出品牌的平台账号。"""
        if channel:
            return await self.db.fetch_all(
                "SELECT a.* FROM channel_accounts a JOIN projects p ON p.brand_id = a.brand_id WHERE p.id = %s AND a.channel = %s ORDER BY a.channel",
                (project_id, channel),
            )
        return await self.db.fetch_all(
            "SELECT a.* FROM channel_accounts a JOIN projects p ON p.brand_id = a.brand_id WHERE p.id = %s ORDER BY a.channel",
            (project_id,),
        )

    async def list_products(self, project_id: str):
        """列出项目生成的渠道成品。"""
        return await self.db.fetch_all(
            "SELECT * FROM channel_products WHERE project_id = %s ORDER BY created_at, channel, version_no", (project_id,)
        )
