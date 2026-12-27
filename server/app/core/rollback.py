"""只保存工作台上的阶段入口。创作要求直接使用项目保存的 brief。"""

import json

from psycopg.types.json import Jsonb

from app.core.errors import require
from app.core.ids import new_id
from app.infrastructure.jobs.queue import try_workflow_thread_lock


STAGES = ("brief", "topics", "draft", "preview", "publications")


async def save_stage(db, stage, state):
    """只保存工作流入口。旧版 records 列保留为空对象，兼容已有数据库。"""
    data = json.dumps(state, default=lambda value: value.isoformat())
    await db.execute(
        "INSERT INTO workflow_stages(project_id, stage, state, records) VALUES (%s, %s, %s, '{}') "
        "ON CONFLICT (project_id, stage) DO UPDATE SET state = EXCLUDED.state, "
        "records = EXCLUDED.records, created_at = now() "
        "WHERE workflow_stages.state->'pending_action'->>'id' IS DISTINCT FROM EXCLUDED.state->'pending_action'->>'id' "
        "OR workflow_stages.state->'publish_plan'->>'id' IS DISTINCT FROM EXCLUDED.state->'publish_plan'->>'id'",
        (state["project_id"], stage, data),
    )


async def _clear_downstream(conn, project_id, stage, state, cutoff):
    """按外键顺序清理后续记录。阶段入口之前的版本和历史继续使用原行。"""
    # 发布登记与入口在同一事务中，发布计划本身要保留。
    if stage == "publications":
        await conn.execute(
            "DELETE FROM publications WHERE project_id = %s AND plan_id = %s",
            (project_id, state["publish_plan"]["id"]),
        )
        await conn.execute(
            "DELETE FROM assets WHERE project_id = %s AND kind = 'export' AND created_at >= %s",
            (project_id, cutoff),
        )
        return

    # 回到预览时，保留已生成的成品、成功页和此前已撤销的计划。
    for table in ("publications", "publish_confirmations", "publish_plans", "releases", "assets", "channel_products"):
        await conn.execute(f"DELETE FROM {table} WHERE project_id = %s AND created_at >= %s", (project_id, cutoff))

    # 当前待办早于入口写入，连同它的决定一起作废。此前的审稿历史继续保留。
    pending = state.get("pending_action")
    task_id = pending["id"] if pending else None
    await conn.execute(
        "DELETE FROM review_decisions WHERE project_id = %s AND (created_at >= %s OR review_task_id = %s)",
        (project_id, cutoff, task_id),
    )
    await conn.execute(
        "DELETE FROM review_tasks WHERE project_id = %s AND (created_at >= %s OR id = %s)",
        (project_id, cutoff, task_id),
    )
    if stage == "preview":
        return

    for table in ("claim_evidence", "manuscript_versions"):
        await conn.execute(f"DELETE FROM {table} WHERE project_id = %s AND created_at >= %s", (project_id, cutoff))
    if stage == "draft":
        # 批准和补证会原地更新稿件，先恢复引用，再删除后续资料集。
        check = state["check_result"]
        cursor = await conn.execute(
            "UPDATE manuscript_versions SET status = %s, source_set_id = %s, check_result = %s "
            "WHERE project_id = %s AND id = %s",
            ("checked" if check["passed"] else "blocked", state["source_set_id"], Jsonb(check),
             project_id, state["draft_version_id"]),
        )
        require(cursor.rowcount, "stage_unavailable", "当前稿件版本不存在，无法回到审稿阶段")
    await conn.execute(
        "DELETE FROM sources WHERE source_set_id IN (SELECT id FROM source_sets WHERE project_id = %s AND created_at >= %s)",
        (project_id, cutoff),
    )
    await conn.execute("DELETE FROM source_sets WHERE project_id = %s AND created_at >= %s", (project_id, cutoff))
    if stage in ("brief", "topics"):
        await conn.execute(
            "DELETE FROM topics WHERE batch_id IN (SELECT id FROM topic_batches WHERE project_id = %s AND created_at >= %s)",
            (project_id, cutoff),
        )
        await conn.execute("DELETE FROM topic_batches WHERE project_id = %s AND created_at >= %s", (project_id, cutoff))


async def rollback(services, project_id, thread_id, stage):
    """清理下游数据、换线程、撤销旧任务和生成新待办一起提交。"""
    async with services.db.transaction() as conn:
        cursor = await conn.execute(
            "SELECT thread_id FROM workflow_runs WHERE project_id = %s FOR UPDATE", (project_id,)
        )
        run = await cursor.fetchone()
        require(run and run["thread_id"] == thread_id, "stale_thread", "项目已变化，请刷新页面")
        require(await try_workflow_thread_lock(conn, thread_id), "workflow_busy", "工作流正在执行，请稍后重试")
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

        state, cutoff = {}, "-infinity"
        if stage != "brief":
            cursor = await conn.execute(
                "SELECT state, created_at FROM workflow_stages WHERE project_id = %s AND stage = %s",
                (project_id, stage),
            )
            entry = await cursor.fetchone()
            require(entry, "stage_unavailable", "项目尚未保存此阶段，请选择其他阶段")
            state, cutoff = entry["state"], entry["created_at"]
            if stage == "publications":
                require(not state.get("publish_confirmation"), "auto_publish", "请回到成品预览重新确认自动发布")

        pending = state.get("pending_action")
        await _clear_downstream(conn, project_id, stage, state, cutoff)
        await conn.execute(
            "DELETE FROM workflow_stages WHERE project_id = %s AND stage = ANY(%s)",
            (project_id, list(STAGES[STAGES.index(stage) + 1:])),
        )
        await conn.execute(
            "DELETE FROM jobs WHERE project_id = %s AND (status <> 'succeeded' OR created_at >= %s)",
            (project_id, cutoff),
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
