"""
稿件版本服务。

初稿和修订稿都保存为独立版本。定稿前核对稿件、资料、核查结果和人工批准记录。
"""

import re
from typing import Any

from psycopg.types.json import Jsonb

from app.core.clinical import DISCLAIMER, is_clinical, strip_generic_advice
from app.core.errors import DomainError, require
from app.core.ids import new_id
from app.core.services.base import BaseService
from app.infrastructure.models import LLM


def normalize_claims(body: str, supplied: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按正文核对风险，保留已有主张编号，补上漏标的诊疗原句。"""
    ids = {claim.get("id") for claim in supplied}
    require(None not in ids and len(ids) == len(supplied), "invalid_claim_ids", "主张编号必须存在且唯一", status_code=502)
    claims = [dict(claim, risk="general") for claim in supplied if claim.get("text") and claim["text"] in body]
    flagged_ids = {claim["id"] for claim in supplied if claim.get("risk") == "medical"}
    for sentence in re.split(r"(?<=[。！？；!?])|\n", body):
        sentence = sentence.strip()
        if not sentence or sentence.startswith("#"):
            continue
        matches = [claim for claim in claims if claim["text"] in sentence]
        flagged = any(claim["id"] in flagged_ids for claim in matches)
        if not is_clinical(sentence, flagged):
            continue
        # 同一句中可能有多个模型摘录，只用最相关的一个编号要求补证。
        relevant = [claim for claim in matches if is_clinical(claim["text"], claim["id"] in flagged_ids)]
        if relevant:
            claim = max(relevant, key=lambda item: len(item["text"]))
            claim.update(text=sentence, risk="medical")
            continue
        number = len(claims) + 1
        while f"checked-{number}" in ids:
            number += 1
        claim_id = f"checked-{number}"
        claims.append({"id": claim_id, "text": sentence, "risk": "medical"})
        ids.add(claim_id)
    return claims


def prepare_draft(content: dict[str, Any]) -> dict[str, Any]:
    """初稿和改稿共用同一份正文与主张，清理后再交给核查和渠道制作。"""
    body = content.get("body") or ""
    claims = normalize_claims(body, content.get("claims") or [])
    if any(claim["risk"] == "medical" for claim in claims):
        if "不能替代专业兽医诊疗" not in body:
            body = body.rstrip() + "\n\n" + DISCLAIMER
    else:
        body = strip_generic_advice(body)
        claims = [claim for claim in claims if claim["text"] in body]
    require(any(line.strip() and not line.lstrip().startswith("#") for line in body.splitlines()),
            "empty_manuscript", "稿件缺少有效正文", status_code=502)
    return {**content, "body": body, "claims": claims}


class ManuscriptService(BaseService):
    def __init__(self, db, llm: LLM) -> None:
        """
        绑定稿件存储和写作模型。

        Args:
            db: 业务数据库访问对象。
            llm: 文本模型实现，支持离线模板或外部接口。
        """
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
        """
        生成并保存初稿或修订稿。

        先按项目、资料集和父版本查找已有稿件。需要生成时，读取当前资料并调用模型。

        Args:
            project_id: 本次创作任务的编号。
            brief: 创作要求，包含栏目、物种、受众、写作要求等信息。
            topic: 本次选中的候选题，包括标题和切入角度。
            source_set_id: 稿件所用的资料集版本编号。
            parent_id: 改稿时使用的父稿编号，初稿为空。
            feedback: 改稿意见，首次写稿时为空。

        Returns:
            完整的稿件记录，包括版本号、正文和主张。
        """
        # 同一写稿步骤被重放时，优先复用已经保存的版本。
        existing = await self.db.fetch_one(
            "SELECT * FROM manuscript_versions WHERE project_id = %s AND source_set_id = %s AND parent_id IS NOT DISTINCT FROM %s ORDER BY version_no DESC LIMIT 1",
            (project_id, source_set_id, parent_id),
        )
        if existing:
            return existing
        parent = await self.get(parent_id) if parent_id else None
        if parent:
            require(parent["project_id"] == project_id, "version_project_mismatch", "父版本不属于当前任务")
        # 使用当前资料集的记录，确保补证后的写稿能看到最新资料。
        references = await self.db.fetch_all(
            "SELECT id, title, url, source_type, published_at::text AS published_at, excerpt, locator, applicable_species, verified, verification_note "
            "FROM sources WHERE source_set_id = %s ORDER BY created_at, id", (source_set_id,)
        )
        generated = await self.llm.write_draft({**brief, "references": references}, topic, feedback, parent)
        generated = prepare_draft(generated)
        # 按当前项目已有版本号计算下一个编号。
        row = await self.db.fetch_one("SELECT COALESCE(MAX(version_no), 0) + 1 AS version_no FROM manuscript_versions WHERE project_id = %s", (project_id,))
        version_id = new_id("draft")
        # 保存稿件时一并保存整理后的主张，供核查节点使用。
        async with self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO manuscript_versions(id, project_id, parent_id, version_no, source_set_id, title, body, claims) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (version_id, project_id, parent_id, row["version_no"], source_set_id,
                 generated["title"], generated["body"], Jsonb(generated["claims"])),
            )
            await conn.execute("UPDATE projects SET updated_at = now() WHERE id = %s", (project_id,))
        return await self.get(version_id)

    async def list_versions(self, project_id: str) -> list[dict[str, Any]]:
        """按版本顺序列出项目稿件。"""
        return await self.db.fetch_all("SELECT * FROM manuscript_versions WHERE project_id = %s ORDER BY version_no", (project_id,))

    async def approve(self, project_id: str, draft_id: str, source_set_id: str, check_result: dict[str, Any], decision: dict[str, Any]) -> None:
        """
        核对项目归属、稿件与资料版本、核查结果及已保存的批准决定。

        所有条件满足后将稿件标为 approved。

        Args:
            project_id: 本次创作任务的编号。
            draft_id: 当前稿件版本编号。
            source_set_id: 稿件所用的资料集版本编号。
            check_result: 与稿件和资料版本对应的核查结果。
            decision: 人工决定，包含待办编号、操作类型及业务参数。
        """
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
