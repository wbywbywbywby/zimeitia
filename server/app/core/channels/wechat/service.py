"""
微信公众号成品制作。

读取已审稿件，补充已核验的资料依据，生成公众号摘要和排版正文。
平台草稿提交与回执查询由 infrastructure/publishers/base.py 处理。
"""

import html
import re
from typing import Any

from psycopg.types.json import Jsonb

from app.core.channels.production import load_build_context
from app.core.errors import require
from app.core.ids import new_id
from app.core.services.manuscripts import ManuscriptService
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
        if line and not line.startswith(("## ", "# ", "- ")):
            paragraphs.append(html.escape(line))
            continue
        flush()
        if line.startswith("## "):
            blocks.append(f"<h2>{html.escape(line[3:])}</h2>")
        elif line.startswith("# "):
            blocks.append(f"<h1>{html.escape(line[2:])}</h1>")
        elif line.startswith("- "):
            blocks.append(f"<p class=\"list-item\">• {html.escape(line[2:])}</p>")
    flush()
    return "\n".join(blocks)


def compact_summary(text: str, limit: int = 108) -> str:
    """
    尽量按完整句子或分句提取摘要。

    Args:
        text: 待处理的文本。
        limit: 摘要允许的最大字符数。

    Returns:
        受长度限制的摘要，无法提取时返回阅读全文的提示。
    """

    plain = re.sub(r"[#>*`\[\]]", "", text).strip()
    clauses = [part.strip() for part in re.split(r"(?<=[。！？；\n])", plain) if part.strip()]
    selected: list[str] = []
    length = 0
    for clause in clauses:
        if len(clause) > limit:
            subclauses = [p.strip() for p in re.split(r"(?<=[，、：])", clause) if p.strip()]
        else:
            subclauses = [clause]
        for part in subclauses:
            if len(part) > limit:
                continue
            if length + len(part) > limit:
                return "".join(selected) or "查看已审全文，了解完整步骤、适用条件和注意事项。"
            selected.append(part)
            length += len(part)
    return "".join(selected) or "查看已审全文，了解完整步骤、适用条件和注意事项。"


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


def render_article(title: str, summary: str, publication_body: str) -> str:
    """
    把正文和摘要组装成带样式的 HTML 文档。

    Args:
        title: 文章标题。
        summary: 显示在文章开头的摘要。
        publication_body: 包含正文及资料依据的 Markdown。

    Returns:
        含正文、标题、摘要和样式的完整 HTML。
    """
    article_html = markdown_to_html(publication_body)
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>{html.escape(title)}</title>"
        "<style>body{max-width:680px;margin:40px auto;padding:0 20px;font-family:'Microsoft YaHei',sans-serif;line-height:1.85;color:#273832;background:#fff}h1{font-size:28px;color:#173f36}h2{margin-top:36px;font-size:22px;border-left:5px solid #e8a87c;padding-left:12px}p{margin:18px 0}.summary{color:#687b74;border-bottom:1px solid #dde5e1;padding-bottom:22px}.list-item{padding-left:8px}</style></head><body>"
        f"<p class=\"summary\">{html.escape(summary)}</p>{article_html}</body></html>"
    )


class WechatService:
    def __init__(self, db, storage: FileStorage, manuscripts: ManuscriptService) -> None:
        """
        绑定公众号成品的数据库、存储和稿件服务。

        Args:
            db: 业务数据库访问对象。
            storage: 本地文件存储，负责解析相对路径及读取文件。
            manuscripts: 稿件服务，按版本编号读取原稿。
        """
        self.db = db
        self.storage = storage
        self.manuscripts = manuscripts

    async def build(self, project_id: str, brief: dict[str, Any], approved_version_id: str, check_result: dict[str, Any]) -> dict[str, Any]:
        """
        按已审版本生成公众号文章。

        有可用成品时直接复用。核查中引用的资料会附在正文末尾，排版完成后保存两种格式。

        Args:
            project_id: 本次创作任务的编号。
            brief: 创作要求，包含物种、受众、写作要求等信息。
            approved_version_id: 已批准的稿件版本编号。
            check_result: 与稿件和资料版本对应的核查结果。

        Returns:
            文章成品、文件编号、来源版本、状态及错误信息。
        """
        latest = await load_build_context(self.db, project_id, approved_version_id, check_result, "wechat")
        if latest["status"] == "ready":
            return await self._result_from_row(latest)
        manuscript = await self.manuscripts.get(approved_version_id)
        brand_id = latest["brand_id"]
        version_no = (latest["version_no"] or 0) + 1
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
        document = render_article(manuscript["title"], summary, publication_body)
        files = []
        error = None
        try:
            base = f"{brand_id}/{project_id}/{approved_version_id}/wechat/{product_id}"
            files = [
                (kind, path, self.storage.write_text(path, text), mime)
                for kind, path, text, mime in (
                    ("wechat_html", f"{base}/article.html", document, "text/html"),
                    ("wechat_markdown", f"{base}/article.md", publication_body, "text/markdown"),
                )
            ]
        except (ValueError, OSError) as exc:
            error = {"message": str(exc)}
        status = "failed" if error else "ready"
        content = {"title": manuscript["title"], "summary": summary}
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO channel_products(id, project_id, source_version_id, channel, version_no, status, content, error) "
                "VALUES (%s, %s, %s, 'wechat', %s, %s, %s, %s) RETURNING *",
                (product_id, project_id, approved_version_id, version_no, status, Jsonb(content), Jsonb(error)),
            )
            row = await cursor.fetchone()
            for kind, path, checksum, mime in files:
                await conn.execute(
                    "INSERT INTO assets(id, project_id, source_version_id, channel, product_id, kind, relative_path, sha256, mime_type) "
                    "VALUES (%s, %s, %s, 'wechat', %s, %s, %s, %s, %s)",
                    (new_id("asset"), project_id, approved_version_id, product_id, kind, path, checksum, mime),
                )
        return await self._result_from_row(row)

    async def result(self, product_id: str) -> dict[str, Any]:
        """读取公众号成品和资源文件信息。"""
        row = await self.db.fetch_one("SELECT * FROM channel_products WHERE id = %s AND channel = 'wechat'", (product_id,))
        require(row is not None, "wechat_product_not_found", "公众号成品不存在", status_code=404)
        return await self._result_from_row(row)

    async def _result_from_row(self, row: dict[str, Any]) -> dict[str, Any]:
        assets = await self.db.fetch_all("SELECT * FROM assets WHERE product_id = %s ORDER BY kind", (row["id"],))
        html_asset = next((asset for asset in assets if asset["kind"] == "wechat_html"), None)
        md_asset = next((asset for asset in assets if asset["kind"] == "wechat_markdown"), None)
        return {
            "id": row["id"],
            "source_version_id": row["source_version_id"],
            "status": row["status"],
            "version_no": row["version_no"],
            **row["content"],
            "html_asset_id": html_asset["id"] if html_asset else None,
            "markdown_asset_id": md_asset["id"] if md_asset else None,
            "assets": assets,
            "error": row["error"],
        }
