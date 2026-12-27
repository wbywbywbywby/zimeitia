"""
候选选题服务。

生成时读取同品牌的历史标题，保存当前项目的新批次。
运营提交选择时，按待办目标核对批次和题目。
"""

from collections import defaultdict
from typing import Any

from app.core.errors import require
from app.core.ids import new_id
from app.core.services.reviews import ReviewService
from app.infrastructure.models import LLM


class TopicService:
    def __init__(self, db, llm: LLM, reviews: ReviewService) -> None:
        """
        绑定选题生成、批次持久化和待办登记所需的服务。

        Args:
            db: 业务数据库访问对象。
            llm: 文本模型实现，支持离线模板或外部接口。
            reviews: 待办和人工决定服务。
        """
        self.db = db
        self.llm = llm
        self.reviews = reviews

    async def propose(self, project_id: str, brief: dict[str, Any]) -> dict[str, Any]:
        """
        查询同品牌的历史选题，调用文本模型生成候选并保存新批次。

        Args:
            project_id: 本次创作任务的编号。
            brief: 创作要求，包含物种、受众、写作要求等信息。

        Returns:
            新批次 topic_batch、待办 pending_action 和清空的 selected_topic_id。
        """
        previous_rows = await self.db.fetch_all(
            "SELECT t.title FROM topics t JOIN topic_batches b ON b.id = t.batch_id JOIN projects p ON p.id = b.project_id WHERE p.brand_id = (SELECT brand_id FROM projects WHERE id = %s) ORDER BY t.created_at", (project_id,)
        )
        count = await self.db.fetch_one("SELECT COUNT(*) AS count FROM topic_batches WHERE project_id = %s", (project_id,))
        batch_no = count["count"] + 1
        generated = await self.llm.generate_topics(brief, [r["title"] for r in previous_rows], batch_no)
        require(len(generated) >= 2, "topic_generation_failed", "模型未生成足够的候选选题", status_code=502)
        batch_id = new_id("batch")
        async with self.db.transaction() as conn:
            # 选题批次和其中的每个选题一起保存，之后审核页面可以准确对应原批次。
            await conn.execute("INSERT INTO topic_batches(id, project_id, batch_no) VALUES (%s, %s, %s)", (batch_id, project_id, batch_no))
            topics = []
            for item in generated:
                topic_id = new_id("topic")
                topic = {"id": topic_id, "title": item["title"], "angle": item["angle"], "reason": item["reason"]}
                topics.append(topic)
                await conn.execute(
                    "INSERT INTO topics(id, batch_id, title, angle, reason) VALUES (%s, %s, %s, %s, %s)",
                    (topic_id, batch_id, topic["title"], topic["angle"], topic["reason"]),
                )
            batch = {"id": batch_id, "batch_no": batch_no, "topics": topics}
            pending = await self.reviews.create_task(project_id, "topic_selection", batch_id, ["select", "regenerate"], {"batch_id": batch_id}, conn=conn)
        return {"topic_batch": batch, "selected_topic_id": None, "pending_action": pending}

    async def get_topic(self, topic_id: str, batch_id: str) -> dict[str, Any]:
        """读取选题详情。"""
        row = await self.db.fetch_one("SELECT * FROM topics WHERE id = %s AND batch_id = %s", (topic_id, batch_id))
        require(row is not None, "topic_not_in_batch", "所选题目不属于当前批次")
        return row

    async def list_batches(self, project_id: str) -> list[dict[str, Any]]:
        """按创建时间列出项目选题批次。"""
        batches = await self.db.fetch_all("SELECT * FROM topic_batches WHERE project_id = %s ORDER BY batch_no", (project_id,))
        if not batches:
            return []
        topics = await self.db.fetch_all(
            "SELECT * FROM topics WHERE batch_id = ANY(%s) ORDER BY created_at, id",
            ([batch["id"] for batch in batches],),
        )
        by_batch = defaultdict(list)
        for topic in topics:
            by_batch[topic["batch_id"]].append(topic)
        return [{**batch, "topics": by_batch[batch["id"]]} for batch in batches]

    async def validate_decision(self, conn, task, payload: dict[str, Any]) -> None:
        """
        在待办事务内核对批次，确认选择的题目属于当前批次。

        Args:
            conn: 登记决定所用的事务连接。
            task: 当前待办记录。
            payload: 本次操作提交的字段。
        """
        require(task["type"] == "topic_selection" and payload["batch_id"] == task["target_id"],
                "stale_topic_batch", "批次已更换，请刷新后重试")
        if payload["action"] == "select":
            topic_id = payload.get("topic_id")
            require(bool(topic_id), "topic_required", "选择选题时必须提供 topic_id", status_code=422)
            cursor = await conn.execute(
                "SELECT 1 FROM topics WHERE id = %s AND batch_id = %s", (topic_id, task["target_id"])
            )
            require(await cursor.fetchone() is not None, "topic_not_in_batch", "所选题目不属于当前批次")
