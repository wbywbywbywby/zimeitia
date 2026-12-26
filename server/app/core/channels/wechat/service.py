"""
微信公众号成品制作。

读取已审稿件，补充已核验的资料依据，生成公众号摘要和排版正文。
平台草稿提交与回执查询由 infrastructure/publishers/base.py 处理。
"""

import html
import re
from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import require
from app.core.ids import new_id
from app.core.services.base import BaseService
from app.core.services.manuscripts import ManuscriptService
from app.infrastructure.models.llm import compact_summary
from app.infrastructure.storage import FileStorage


def markdown_to_html(markdown: str) -> str:
    """把文章 Markdown 转成微信公众号可用的 HTML。"""
    blocks: list[str] = []
    paragraphs: list[str] = []

    def flush() -> None:
        """
        将连续的正文行合并为一个段落，保留段内换行，然后清空缓冲区。
        """
        if paragraphs:
            blocks.append("<p>" + "<br>".join(paragraphs) + "</p>")
            paragraphs.clear()

    for raw in markdown.splitlines():
        line = raw.strip()
        if not line:
            flush()
        elif line.startswith("## "):
            flush()
            blocks.append(f"<h2>{html.escape(line[3:])}</h2>")
        elif line.startswith("# "):
            flush()
            blocks.append(f"<h1>{html.escape(line[2:])}</h1>")
        elif line.startswith("- "):
            flush()
            blocks.append(f"<p class=\"list-item\">• {html.escape(line[2:])}</p>")
        else:
            paragraphs.append(html.escape(line))
    flush()
    return "\n".join(blocks)


def assemble_article(manuscript, brief, citations):
    """按本次核查采用的资料生成公众号正文和摘要。"""
    summary = compact_summary(re.sub(r"[#*\n]", "", manuscript["body"]), 120)
    if any(claim.get("risk") == "medical" for claim in manuscript["claims"]):
        summary = f"适用物种：{brief['species']}。{compact_summary(manuscript['body'], 64)} 科普不能替代专业兽医诊疗，持续或加重的不适请及时就医。"
    publication_body = manuscript["body"]
    if citations:
        publication_body += "\n\n## 资料依据\n\n" + "\n".join(
            f"- {row['title']}（{row['locator']}），适用范围：{row['scope']} {row['url'] or ''}".rstrip()
            for row in citations
        )
        scopes = "；".join(dict.fromkeys(row["scope"] for row in citations))
        summary = f"适用范围：{scopes}。{summary}"
    return publication_body, summary


def render_article(title: str, summary: str, publication_body: str) -> tuple[str, str]:
    """
    把正文和摘要组装成带样式的 HTML 文档。

    Args:
        title: 文章标题。
        summary: 显示在文章开头的摘要。
        publication_body: 包含正文及资料依据的 Markdown。

    Returns:
        正文 HTML 片段及含标题、摘要和样式的完整 HTML。
    """
    article_html = markdown_to_html(publication_body)
    document = (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>{html.escape(title)}</title>"
        "<style>body{max-width:680px;margin:40px auto;padding:0 20px;font-family:'Microsoft YaHei',sans-serif;line-height:1.85;color:#273832;background:#fff}h1{font-size:28px;color:#173f36}h2{margin-top:36px;font-size:22px;border-left:5px solid #e8a87c;padding-left:12px}p{margin:18px 0}.summary{color:#687b74;border-bottom:1px solid #dde5e1;padding-bottom:22px}.list-item{padding-left:8px}</style></head><body>"
        f"<p class=\"summary\">{html.escape(summary)}</p>{article_html}</body></html>"
    )
    return article_html, document


class WechatService(BaseService):
    def __init__(self, db, storage: FileStorage, manuscripts: ManuscriptService) -> None:
        """
        绑定公众号成品的数据库、存储和稿件服务。

        Args:
            db: 业务数据库访问对象。
            storage: 本地文件存储，负责解析相对路径及读取文件。
            manuscripts: 稿件服务，按版本编号读取原稿。
        """
        super().__init__(db)
        self.storage = storage
        self.manuscripts = manuscripts

    async def build(self, project_id: str, brand_id: str, brief: dict[str, Any], approved_version_id: str, check_result: dict[str, Any]) -> dict[str, Any]:
        """
        按已审版本生成公众号文章。

        有可用成品时直接复用。核查中引用的资料会附在正文末尾，排版完成后保存两种格式。

        Args:
            project_id: 本次创作任务的编号。
            brand_id: 品牌编号。
            brief: 创作要求，包含栏目、物种、受众、写作要求等信息。
            approved_version_id: 已批准的稿件版本编号。
            check_result: 与稿件和资料版本对应的核查结果。

        Returns:
            文章成品、文件编号、来源版本、状态及错误信息。
        """
        require(check_result.get("draft_version_id") == approved_version_id and check_result.get("passed") is True, "unapproved_source", "公众号成品只能读取核查通过的已审版本")
        latest = await self.db.fetch_one(
            "SELECT * FROM channel_products WHERE project_id = %s AND source_version_id = %s AND channel = 'wechat' ORDER BY version_no DESC LIMIT 1",
            (project_id, approved_version_id),
        )
        if latest and latest["status"] == "ready":
            return await self.result(latest["id"])
        manuscript = await self.manuscripts.get(approved_version_id)
        number = await self.db.fetch_one(
            "SELECT COALESCE(MAX(version_no), 0) + 1 AS n FROM channel_products WHERE project_id = %s AND source_version_id = %s AND channel = 'wechat'",
            (project_id, approved_version_id),
        )
        product_id = new_id("wechatdoc")
        citations = []
        evidence_ids = check_result.get("evidence_record_ids", [])
        # 只展示本次核查实际采用的证据，避免把其他版本的资料带进正文。
        if evidence_ids:
            citations = await self.db.fetch_all(
                "SELECT s.title, s.url, ce.locator, ce.scope FROM claim_evidence ce "
                "JOIN sources s ON s.id = ce.source_id WHERE ce.draft_version_id = %s "
                "AND ce.source_set_id = %s AND ce.id = ANY(%s) ORDER BY s.title, ce.id",
                (approved_version_id, manuscript["source_set_id"], evidence_ids),
            )
        publication_body, summary = assemble_article(manuscript, brief, citations)
        article_html, document = render_article(manuscript["title"], summary, publication_body)
        error = None
        status = "ready"
        try:
            text_blocks = [line.strip() for line in manuscript["body"].splitlines() if line.strip()]
            if any(html.escape(line.removeprefix("## ").removeprefix("# ").removeprefix("- ")) not in article_html for line in text_blocks):
                raise ValueError("排版稿标题或正文校验失败")
            if any(claim.get("risk") == "medical" for claim in manuscript["claims"]) and "不能替代专业兽医诊疗" not in document:
                raise ValueError("公众号排版稿缺少必要诊疗提示")
            base = f"{brand_id}/{project_id}/{approved_version_id}/wechat/{product_id}"
            html_sum = self.storage.write_text(f"{base}/article.html", document)
            md_sum = self.storage.write_text(f"{base}/article.md", publication_body)
            async with self.db.transaction() as conn:
                await conn.execute(
                    "INSERT INTO channel_products(id, project_id, source_version_id, channel, version_no, status, content) VALUES (%s, %s, %s, 'wechat', %s, %s, %s)",
                    (product_id, project_id, approved_version_id, number["n"], status, Jsonb({"title": manuscript["title"], "summary": summary})),
                )
                for kind, path, checksum, mime in (("wechat_html", f"{base}/article.html", html_sum, "text/html"), ("wechat_markdown", f"{base}/article.md", md_sum, "text/markdown")):
                    await conn.execute(
                        "INSERT INTO assets(id, project_id, source_version_id, channel, product_id, kind, relative_path, sha256, mime_type) VALUES (%s, %s, %s, 'wechat', %s, %s, %s, %s, %s)",
                        (new_id("asset"), project_id, approved_version_id, product_id, kind, path, checksum, mime),
                    )
        except Exception as exc:
            status = "failed"
            error = {"message": str(exc)}
            await self.db.execute(
                "INSERT INTO channel_products(id, project_id, source_version_id, channel, version_no, status, content, error) VALUES (%s, %s, %s, 'wechat', %s, %s, %s, %s)",
                (product_id, project_id, approved_version_id, number["n"], status, Jsonb({"title": manuscript["title"], "summary": summary}), Jsonb(error)),
            )
        return await self.result(product_id)

    async def result(self, product_id: str) -> dict[str, Any]:
        """读取公众号成品和资源文件信息。"""
        row = await self.db.fetch_one("SELECT * FROM channel_products WHERE id = %s AND channel = 'wechat'", (product_id,))
        require(row is not None, "wechat_product_not_found", "公众号成品不存在", status_code=404)
        assets = await self.db.fetch_all("SELECT * FROM assets WHERE product_id = %s ORDER BY kind", (product_id,))
        html_asset = next((asset for asset in assets if asset["kind"] == "wechat_html"), None)
        md_asset = next((asset for asset in assets if asset["kind"] == "wechat_markdown"), None)
        return {
            "product_id": product_id,
            "document_version_id": product_id,
            "source_version_id": row["source_version_id"],
            "status": row["status"],
            "version_no": row["version_no"],
            **row["content"],
            "html_asset_id": html_asset["id"] if html_asset else None,
            "markdown_asset_id": md_asset["id"] if md_asset else None,
            "assets": assets,
            "error": row["error"],
        }
