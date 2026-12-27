"""双渠道制作共用的稿件核查与项目查询。"""

from app.core.errors import require


async def load_build_context(db, project_id, approved_version_id, check_result, channel):
    """读取项目品牌和当前已审稿件在指定渠道的最新成品。"""
    label = {"xhs": "小红书", "wechat": "公众号"}[channel]
    require(
        check_result.get("draft_version_id") == approved_version_id and check_result.get("passed") is True,
        "unapproved_source", f"{label}成品只能读取核查通过的已审版本",
    )
    row = await db.fetch_one(
        "SELECT p.brand_id, p.brand_snapshot, b.name, cp.id, cp.status, cp.version_no, "
        "cp.source_version_id, cp.content, cp.error "
        "FROM projects p JOIN brands b ON b.id = p.brand_id "
        "LEFT JOIN channel_products cp ON cp.project_id = p.id AND cp.source_version_id = %s AND cp.channel = %s "
        "WHERE p.id = %s ORDER BY cp.version_no DESC LIMIT 1",
        (approved_version_id, channel, project_id),
    )
    require(row is not None, "project_not_found", "创作任务不存在", status_code=404)
    return row
