import re
from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import DomainError, require
from app.core.ids import new_id
from app.core.services.base import BaseService
from app.infrastructure.models import LLM


def normalize_claims(body: str, supplied: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """整理模型给出的主张，补齐稳定编号和默认字段。"""
    # 模型可能漏标诊疗主张，所以这里再扫描正文，避免危险内容绕过资料核查。
    claims = [dict(claim) for claim in supplied]
    ids = {claim.get("id") for claim in claims}
    require(None not in ids and len(ids) == len(claims), "invalid_claim_ids", "主张编号必须存在且唯一", status_code=502)
    for claim in claims:
        if claim.get("risk") not in {"general", "medical"}:
            claim["risk"] = "medical"
    for sentence in re.split(r"[。！？；\n]", body):
        sentence = sentence.strip()
        if not re.search(r"确诊|诊断为|可诊断|可以诊断|用药|服用|给药|剂量|治疗|疫苗|驱虫|毫克|mg/kg", sentence, re.I):
            continue
        matched = [claim for claim in claims if claim.get("text") and claim["text"] in sentence]
        if matched:
            for claim in matched:
                claim["risk"] = "medical"
        else:
            number = len(claims) + 1
            while f"checked-{number}" in ids:
                number += 1
            claim_id = f"checked-{number}"
            claims.append({"id": claim_id, "text": sentence, "risk": "medical"})
            ids.add(claim_id)
    return claims


class ManuscriptService(BaseService):
    def __init__(self, db, llm: LLM) -> None:
        """执行“__init__”这一步业务逻辑。"""
        super().__init__(db)
        self.llm = llm

    async def get(self, version_id: str) -> dict[str, Any]:
        """读取稿件版本及关联主张。"""
        row = await self.db.fetch_one("SELECT * FROM manuscript_versions WHERE id = %s", (version_id,))
        if not row:
            raise DomainError("manuscript_not_found", "稿件版本不存在", status_code=404)
        return row

    async def write(
        self,
        project_id: str,
        brief: dict[str, Any],
        topic: dict[str, Any],
        source_set_id: str,
        *,
        parent_id: str | None = None,
        feedback: str | None = None,
    ) -> dict[str, Any]:
        """保存新的稿件版本及其主张。"""
        existing = await self.db.fetch_one(
            "SELECT * FROM manuscript_versions WHERE project_id = %s AND source_set_id = %s AND parent_id IS NOT DISTINCT FROM %s ORDER BY version_no DESC LIMIT 1",
            (project_id, source_set_id, parent_id),
        )
        if existing:
            return existing
        parent = await self.get(parent_id) if parent_id else None
        if parent:
            require(parent["project_id"] == project_id, "version_project_mismatch", "父版本不属于当前任务")
        references = await self.db.fetch_all(
            "SELECT id, title, url, source_type, published_at::text AS published_at, excerpt, locator, applicable_species, verified, verification_note "
            "FROM sources WHERE source_set_id = %s ORDER BY created_at, id", (source_set_id,)
        )
        generated = await self.llm.write_draft({**brief, "references": references}, topic, feedback, parent)
        require(bool(generated.get("body")), "empty_manuscript", "模型未生成正文", status_code=502)
        # 版本号在事务内按当前最大值递增，确保同一个项目的历史顺序清楚。
        row = await self.db.fetch_one("SELECT COALESCE(MAX(version_no), 0) + 1 AS version_no FROM manuscript_versions WHERE project_id = %s", (project_id,))
        version_id = new_id("draft")
        async with self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO manuscript_versions(id, project_id, parent_id, version_no, source_set_id, title, body, claims) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (version_id, project_id, parent_id, row["version_no"], source_set_id, generated["title"], generated["body"], Jsonb(normalize_claims(generated["body"], generated.get("claims") or []))),
            )
        return await self.get(version_id)

    async def list_versions(self, project_id: str) -> list[dict[str, Any]]:
        """按版本顺序列出项目稿件。"""
        return await self.db.fetch_all("SELECT * FROM manuscript_versions WHERE project_id = %s ORDER BY version_no", (project_id,))

    async def approve(self, project_id: str, draft_id: str, source_set_id: str, check_result: dict[str, Any], decision: dict[str, Any]) -> None:
        """记录审核通过的稿件版本。"""
        manuscript = await self.get(draft_id)
        require(manuscript["project_id"] == project_id, "version_project_mismatch", "稿件不属于当前任务")
        require(manuscript["source_set_id"] == source_set_id, "source_version_changed", "资料集已变化，不能沿用旧批准")
        require(check_result.get("draft_version_id") == draft_id, "stale_check_result", "核查结果不属于当前稿件")
        require(check_result.get("source_set_id") == source_set_id, "stale_check_result", "核查结果不属于当前资料集")
        require(check_result.get("passed") is True, "evidence_blocked", "核查未通过，不能定稿")
        require(decision.get("draft_version_id") == draft_id and decision.get("action") == "approve", "stale_approval", "人工批准不属于当前稿件")
        saved = await self.db.fetch_one(
            "SELECT d.action, d.payload, t.target_id FROM review_decisions d JOIN review_tasks t ON t.id = d.review_task_id WHERE d.id = %s AND d.project_id = %s",
            (decision.get("decision_id"), project_id),
        )
        require(saved is not None and saved["action"] == "approve" and saved["target_id"] == draft_id, "stale_approval", "批准记录无效或属于旧版本")
        await self.db.execute("UPDATE manuscript_versions SET status = 'approved' WHERE id = %s", (draft_id,))
"""管理稿件版本，以及稿件内容和主张的保存读取。"""

