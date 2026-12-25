from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import DomainError
from app.core.ids import new_id
from app.core.services.base import BaseService


class ProjectService(BaseService):
    def __init__(self, db, publisher_provider: str = "test"):
        """执行“__init__”这一步业务逻辑。"""
        super().__init__(db)
        self.publisher_provider = publisher_provider

    async def create(self, brief: dict[str, Any], brand_name: str, brand_id: str | None = None) -> dict[str, Any]:
        """创建项目、工作流运行记录和第一条后台任务。"""
        project_id = new_id("proj")
        new_brand = brand_id is None
        brand_id = brand_id or new_id("brand")
        thread_id = new_id("thread")
        job_id = new_id("job")
        brand_config = {
            "name": brand_name,
            "version": brief["brand_config_version"],
            "tone": brief.get("tone", "温和、清楚、不制造焦虑"),
        }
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
                "INSERT INTO workflow_runs(project_id, thread_id, status, current_node) VALUES (%s, %s, 'queued', 'START')",
                (project_id, thread_id),
            )
            await conn.execute(
                "INSERT INTO jobs(id, project_id, thread_id, job_type, payload, dedupe_key) VALUES (%s, %s, %s, 'workflow', %s, %s)",
                (job_id, project_id, thread_id, Jsonb({"action": "start", "brief": brief}), f"workflow:{project_id}"),
            )
            for channel, name in (("xhs", "小红书测试账号"), ("wechat", "微信公众号测试账号")) if new_brand and self.publisher_provider == "test" else ():
                await conn.execute(
                    "INSERT INTO channel_accounts(id, brand_id, channel, name, authorized, provider) VALUES (%s, %s, %s, %s, true, 'test')",
                    (new_id("account"), brand_id, channel, name),
                )
        return {"brand_id": brand_id, "project_id": project_id, "thread_id": thread_id, "job_id": job_id, "status": "queued"}

    async def mark_stage(self, project_id: str, stage: str, status: str = "running") -> None:
        """更新项目当前执行到的步骤。"""
        await self.db.execute(
            "UPDATE projects SET status = %s, current_stage = %s, updated_at = now() WHERE id = %s",
            (status, stage, project_id),
        )
        await self.db.execute(
            "UPDATE workflow_runs SET status = %s, current_node = %s, updated_at = now() WHERE project_id = %s",
            (status, stage, project_id),
        )

    async def get(self, project_id: str) -> dict[str, Any]:
        """读取项目详情，不存在时返回业务错误。"""
        project = await self.db.fetch_one(
            "SELECT p.*, b.name AS brand_name, w.thread_id, w.status AS workflow_status, w.last_error "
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
        return {
            **project,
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

"""管理品牌和创作项目的创建、读取及状态查询。"""

