"""手动发布的文件导出和链接回填。"""

import io
import json
import zipfile
from typing import Any
from urllib.parse import urlparse

from psycopg.types.json import Jsonb

from app.core.errors import require
from app.core.ids import new_id
from app.core.services.publishing import PublishingService
from app.infrastructure.storage import FileStorage


def build_archive(product, publication, storage: FileStorage) -> bytes:
    """
    把指定渠道的成品打成 ZIP。

    小红书包包含图片和配套文案，公众号包包含 HTML 与 Markdown。两种包都包含清单。

    Args:
        product: 要导出的渠道成品，包括内容和文件信息。
        publication: 渠道发布记录，包含平台任务号和当前状态。
        storage: 本地文件存储，负责解析相对路径及读取文件。

    Returns:
        压缩包的二进制内容，由调用方决定保存位置。
    """
    channel = publication["channel"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if channel == "xhs":
            for image in product["images"]:
                archive.writestr(f"images/page-{image['page_no']:02d}.png", storage.read_bytes(image["relative_path"]))
            text = "\n\n".join((product["title"], product["caption"], " ".join(product["tags"])))
            archive.writestr("caption.txt", text)
            manifest = {"release_id": publication["release_id"], "product": product}
        else:
            for asset in product["assets"]:
                name = "article.html" if asset["kind"] == "wechat_html" else "article.md"
                archive.writestr(name, storage.read_bytes(asset["relative_path"]))
            manifest = {"release_id": publication["release_id"], "product_id": product["id"]}
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, default=str, indent=2))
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


async def export(publishing: PublishingService, publication_id: str, operator_id: str) -> dict[str, Any]:
    """
    为手动发布生成 ZIP。平台授权不足时也可以走手动导出。

    Args:
        publishing: 发布记录、成品和文件存储的访问入口。
        publication_id: 单个渠道的发布记录编号。
        operator_id: 由服务端确认的操作人编号。

    Returns:
        文件信息及是否复用已有导出包，下载地址由 API 层补充。
    """
    async with publishing.db.transaction() as conn:
        # 在锁内读取状态和已导出的素材，处理两次点击同时到达的情况。
        publication = await publishing.get_publication(publication_id, conn=conn)
        permission_fallback = (
            publication["mode"] == "auto" and publication["status"] == "failed" and not publication["platform_task_id"]
            and (publication["error"] or {}).get("code") in {"platform_authorization_missing", "platform_permission_denied"}
        )
        require(publication["status"] in {"pending_export", "awaiting_backfill"} or permission_fallback,
                "export_not_allowed", "当前发布状态不允许手动导出")
        if publication["export_asset_id"]:
            asset = await publishing.get_asset(publication["export_asset_id"])
            return {"publication_id": publication_id, "asset": asset, "duplicate": True}
        release = await publishing.get_release(publication["release_id"])
        channel = publication["channel"]
        service = publishing.xhs if channel == "xhs" else publishing.wechat
        product = await service.result(release[f"{channel}_product_id"])
        relative = f"exports/{publication['project_id']}/{publication_id}-{channel}.zip"
        checksum = publishing.storage.write_bytes(relative, build_archive(product, publication, publishing.storage))
        asset_id = new_id("asset")
        cursor = await conn.execute(
            "INSERT INTO assets(id, project_id, source_version_id, channel, kind, relative_path, sha256, mime_type, metadata) "
            "VALUES (%s, %s, %s, %s, 'export', %s, %s, 'application/zip', %s) RETURNING *",
            (asset_id, publication["project_id"], publication["source_version_id"], channel, relative, checksum, Jsonb({"publication_id": publication_id})),
        )
        asset = await cursor.fetchone()
        await conn.execute(
            "UPDATE publications SET status = 'awaiting_backfill', mode = CASE WHEN %s THEN 'manual' ELSE mode END, export_asset_id = %s, exported_by = %s, exported_at = now(), updated_at = now() WHERE id = %s",
            (permission_fallback, asset_id, operator_id, publication_id),
        )
    return {"publication_id": publication_id, "asset": asset, "duplicate": False, "status": "awaiting_backfill"}


async def backfill(publishing: PublishingService, publication_id: str, url: str, operator_id: str) -> dict[str, Any]:
    """保存或修正手动发布链接，重复提交同一地址时保留原回执。"""
    url = url.strip()
    async with publishing.db.transaction() as conn:
        publication = await publishing.get_publication(publication_id, conn=conn)
        require(publication["mode"] == "manual" and publication["status"] in {"awaiting_backfill", "succeeded"},
                "backfill_not_allowed", "手动导出后才可回填链接")
        validate_link(publication, url)
        if publication["manual_url"] != url:
            cursor = await conn.execute(
                "UPDATE publications SET status = 'succeeded', manual_url = %s, backfilled_by = %s, "
                "backfilled_at = now(), receipt = %s, updated_at = now() WHERE id = %s RETURNING *",
                (url, operator_id, Jsonb({"method": "manual_backfill", "verified_by": operator_id}), publication_id),
            )
            publication = {**await cursor.fetchone(), "source_version_id": publication["source_version_id"]}
    await publishing.mark_project_if_published(publication)
    return publication
