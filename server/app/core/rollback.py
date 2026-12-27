"""只保存工作台上的阶段入口。创作要求直接使用项目保存的 brief。"""

import json

from psycopg.types.json import Jsonb

from app.core.errors import require
from app.core.ids import new_id
from app.infrastructure.jobs.queue import WORKFLOW_THREAD_LOCK_NAMESPACE


STAGES = ("brief", "topics", "draft", "preview", "publications")

# 先恢复父表，删除时反过来。表名和条件均为固定值。
TABLES = {
    "topic_batches": "project_id = %s",
    "topics": "batch_id IN (SELECT id FROM topic_batches WHERE project_id = %s)",
    "source_sets": "project_id = %s",
    "sources": "source_set_id IN (SELECT id FROM source_sets WHERE project_id = %s)",
    "manuscript_versions": "project_id = %s",
    "claim_evidence": "project_id = %s",
    "review_tasks": "project_id = %s",
    "review_decisions": "project_id = %s",
    "channel_products": "project_id = %s",
    "assets": "project_id = %s",
    "releases": "project_id = %s",
    "publish_plans": "project_id = %s",
    "publish_confirmations": "project_id = %s",
    "publications": "project_id = %s",
}


async def save_stage(db, stage, state):
    project_id = state["project_id"]
    # 同一待办恢复时会再次进入节点，保留决策前的快照。
    if state.get("pending_action"):
        previous = await db.fetch_one(
            "SELECT 1 FROM workflow_stages WHERE project_id = %s AND stage = %s "
            "AND state->'pending_action'->>'id' = %s",
            (project_id, stage, state["pending_action"]["id"]),
        )
        if previous:
            return
    fields = [
        f"'{table}', (SELECT jsonb_agg(t) FROM {table} t WHERE {condition})"
        for table, condition in TABLES.items()
    ]
    # 成品素材的时间戳需要转成 JSON 字符串。
    data = json.dumps(state, default=lambda value: value.isoformat())
    await db.execute(
        "INSERT INTO workflow_stages(project_id, stage, state, records) "
        f"SELECT %s, %s, %s, jsonb_build_object({', '.join(fields)}) "
        "ON CONFLICT (project_id, stage) DO UPDATE SET state = EXCLUDED.state, "
        "records = EXCLUDED.records, created_at = now()",
        (project_id, stage, data, *([project_id] * len(TABLES))),
    )


async def restore_records(conn, project_id, records):
    for table, condition in reversed(TABLES.items()):
        await conn.execute(f"DELETE FROM {table} WHERE {condition}", (project_id,))
    for table in TABLES:
        if records.get(table):
            await conn.execute(
                f"INSERT INTO {table} SELECT * FROM jsonb_populate_recordset(NULL::{table}, %s)",
                (Jsonb(records[table]),),
            )


async def rollback(services, project_id, thread_id, stage):
    """恢复业务数据、换线程、撤销旧任务和生成新待办一起提交。"""
    async with services.db.transaction() as conn:
        cursor = await conn.execute(
            "SELECT thread_id FROM workflow_runs WHERE project_id = %s FOR UPDATE", (project_id,)
        )
        run = await cursor.fetchone()
        require(run and run["thread_id"] == thread_id, "stale_thread", "项目已变化，请刷新页面")
        cursor = await conn.execute(
            "SELECT pg_try_advisory_xact_lock(%s::int4, hashtext(%s)) AS locked",
            (WORKFLOW_THREAD_LOCK_NAMESPACE, thread_id),
        )
        require((await cursor.fetchone())["locked"], "workflow_busy", "工作流正在执行，请稍后重试")
        cursor = await conn.execute("SELECT status FROM jobs WHERE project_id = %s FOR UPDATE", (project_id,))
        require(all(job["status"] != "running" for job in await cursor.fetchall()),
                "workflow_busy", "后台任务正在执行，请稍后重试")
        cursor = await conn.execute(
            "SELECT status, platform_task_id FROM publications WHERE project_id = %s FOR UPDATE", (project_id,)
        )
        for publication in await cursor.fetchall():
            require(not publication["platform_task_id"] and publication["status"] not in {
                "processing", "result_unknown", "succeeded"
            }, "already_published", "已有发布记录或平台已受理，无法回滚")

        state, records, cutoff = {}, {}, None
        if stage != "brief":
            cursor = await conn.execute(
                "SELECT state, records, created_at FROM workflow_stages WHERE project_id = %s AND stage = %s",
                (project_id, stage),
            )
            entry = await cursor.fetchone()
            require(entry, "stage_unavailable", "项目尚未保存此阶段，请选择其他阶段")
            state, records, cutoff = entry["state"], entry["records"], entry["created_at"]
            if stage == "publications":
                require(not state.get("publish_confirmation"), "auto_publish", "请回到成品预览重新确认自动发布")

        pending = state.get("pending_action")
        if pending:
            for table, key in (("review_tasks", "id"), ("review_decisions", "review_task_id")):
                records[table] = [row for row in records[table] or [] if row[key] != pending["id"]]
        await restore_records(conn, project_id, records)
        await conn.execute(
            "DELETE FROM workflow_stages WHERE project_id = %s AND stage = ANY(%s)",
            (project_id, list(STAGES[STAGES.index(stage) + 1:])),
        )
        await conn.execute(
            "DELETE FROM jobs WHERE project_id = %s AND (status <> 'succeeded' OR created_at >= %s OR %s::timestamptz IS NULL)",
            (project_id, cutoff, cutoff),
        )
        new_thread = new_id("thread")
        status = "editing" if stage == "brief" else "queued"
        await conn.execute(
            "UPDATE workflow_runs SET thread_id = %s, status = %s, last_error = NULL, updated_at = now() "
            "WHERE project_id = %s", (new_thread, status, project_id),
        )
        await conn.execute(
            "UPDATE projects SET status = %s, current_stage = %s, updated_at = now() WHERE id = %s",
            (status, stage, project_id),
        )
        if pending:
            state["pending_action"] = await services.reviews.create_task(
                project_id, pending["type"], pending["target_id"], pending["allowed_actions"], pending["payload"], conn=conn,
            )
        if state:
            await services.projects.enqueue_start(conn, project_id, new_thread, state)
        return {"thread_id": new_thread, "stage": stage}
