"""
资料集与证据核查服务。

证据关联由稿件版本、资料集和主张编号共同定位。新稿即使复用主张编号，
也需要建立能支持当前版本的证据关联。
"""

from collections import defaultdict
from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import DomainError, require
from app.core.ids import iso_now, new_id
from app.core.services.manuscripts import ManuscriptService
from app.core.services.reviews import ReviewService


VERIFIED_TYPES = {"veterinary_guideline", "veterinary_institution", "peer_reviewed"}


def check_claim(claim_id, records, species):
    # 先检查明确标记的冲突。即使另有支持资料，冲突也会阻止这一条主张通过。
    if any((item.get("verification_note") or "").strip().startswith("冲突") for item in records):
        return {"code": "conflicting_evidence", "claim_id": claim_id, "message": "有冲突资料，请退回修订并重新核查"}, []
    # 诊疗主张必须有经过核验、适用于当前物种且能定位原文的资料。
    ids = [
        item["evidence_id"] for item in records
        if item.get("verified") and item.get("source_type") in VERIFIED_TYPES
        and item.get("published_at") and item.get("excerpt")
        and item.get("evidence_locator") and item.get("scope")
        and species in item.get("applicable_species", [])
    ]
    if ids:
        return None, ids
    return {
        "code": "missing_verified_veterinary_evidence", "claim_id": claim_id,
        "message": "诊疗主张缺少已核验且适用于当前物种的兽医依据",
    }, []


class EvidenceService:
    def __init__(self, db, manuscripts: ManuscriptService, reviews: ReviewService) -> None:
        """
        绑定稿件读取、资料存储和待办服务。

        Args:
            db: 业务数据库访问对象。
            manuscripts: 稿件服务，按版本编号读取原稿。
            reviews: 待办和人工决定服务。
        """
        self.db = db
        self.manuscripts = manuscripts
        self.reviews = reviews

    async def create_initial(self, project_id: str, brief: dict[str, Any]) -> str:
        """
        创建或复用项目的第一版资料集。

        Args:
            project_id: 本次创作任务的编号。
            brief: 创作要求，包含物种、受众、写作要求等信息。

        Returns:
            初始资料集编号。
        """
        existing = await self.db.fetch_one("SELECT id FROM source_sets WHERE project_id = %s AND version_no = 1", (project_id,))
        if existing:
            return existing["id"]
        source_set_id = new_id("sourceset")
        async with self.db.transaction() as conn:
            await conn.execute("INSERT INTO source_sets(id, project_id, version_no) VALUES (%s, %s, 1)", (source_set_id, project_id))
            for reference in brief.get("references", []):
                await self._insert_source(conn, source_set_id, reference)
        return source_set_id

    async def _insert_source(self, conn, source_set_id: str, data: dict[str, Any]) -> str:
        """把已校验的资料写入指定资料集，保留核验状态。"""
        source_id = new_id("source")
        await conn.execute(
            "INSERT INTO sources(id, source_set_id, title, url, source_type, published_at, excerpt, locator, applicable_species, verified, verification_note) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                source_id, source_set_id, data["title"], data.get("url"), data.get("source_type", "other"), data.get("published_at"),
                data.get("excerpt", ""), data.get("locator"), Jsonb(data.get("applicable_species", [])),
                data.get("verified", False), data.get("verification_note"),
            ),
        )
        return source_id

    async def verify(self, project_id: str, draft_id: str, source_set_id: str, brief: dict[str, Any]) -> dict[str, Any]:
        """
        核查当前稿件中的诊疗主张。

        逐项检查来源类型、核验标记、日期、摘录、原文位置、适用范围及物种。
        存在冲突或缺少可靠资料时，只允许补证或改稿。

        Args:
            project_id: 本次创作任务的编号。
            draft_id: 当前稿件版本编号。
            source_set_id: 稿件所用的资料集版本编号。
            brief: 创作要求，包含物种、受众、写作要求等信息。

        Returns:
            核查结果、对应的审稿待办和清空的旧决定。
        """
        manuscript = await self.manuscripts.get(draft_id)
        require(manuscript["source_set_id"] == source_set_id, "source_version_mismatch", "稿件与资料版本不一致")
        medical_claims = [claim["id"] for claim in manuscript["claims"] if claim.get("risk") == "medical"]
        records_by_claim = defaultdict(list)
        if medical_claims:
            records = await self.db.fetch_all(
                "SELECT ce.claim_id, ce.id AS evidence_id, ce.locator AS evidence_locator, ce.scope, "
                "s.verified, s.source_type, s.published_at, s.excerpt, s.applicable_species, s.verification_note "
                "FROM claim_evidence ce JOIN sources s ON s.id = ce.source_id "
                "WHERE ce.draft_version_id = %s AND ce.source_set_id = %s AND ce.claim_id = ANY(%s)",
                (draft_id, source_set_id, medical_claims),
            )
            for record in records:
                records_by_claim[record["claim_id"]].append(record)
        issues = []
        evidence_ids: list[str] = []
        for claim_id in medical_claims:
            issue, ids = check_claim(claim_id, records_by_claim[claim_id], brief.get("species"))
            if issue:
                issues.append(issue)
            evidence_ids.extend(ids)
        result = {
            "id": new_id("check"),
            "draft_version_id": draft_id,
            "source_set_id": source_set_id,
            "passed": not issues,
            "issues": issues,
            "evidence_record_ids": evidence_ids,
            "checked_at": iso_now(),
        }
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE manuscript_versions SET check_result = %s, status = %s WHERE id = %s",
                (Jsonb(result), "checked" if not issues else "blocked", draft_id),
            )
            allowed = ["approve", "revise"] if not issues else ["supplement", "revise"]
            pending = await self.reviews.create_task(project_id, "draft_review", draft_id, allowed, {"draft_version_id": draft_id, "source_set_id": source_set_id, "check_result": result}, conn=conn)
        return {"check_result": result, "pending_action": pending, "review_decision": None}

    async def supplement(self, project_id: str, draft_id: str, old_source_set_id: str, additions: list[dict[str, Any]]) -> str:
        """
        复制原资料集并添加新的主张证据关联，将当前稿件指向新资料集。

        Args:
            project_id: 本次创作任务的编号。
            draft_id: 当前稿件版本编号。
            old_source_set_id: 补证前的资料集版本编号。
            additions: 补充资料及其对应的主张、原文位置和适用范围。

        Returns:
            新资料集编号。原稿正文和版本号保留，旧核查结果清空。
        """
        new_set_id = new_id("sourceset")
        async with self.db.transaction() as conn:
            # 补资料时新建版本并复制旧资料，留下完整历史，旧版本也能追溯。
            cursor = await conn.execute("SELECT 1 FROM source_sets WHERE id = %s AND project_id = %s FOR UPDATE", (old_source_set_id, project_id))
            require(await cursor.fetchone() is not None, "source_set_not_found", "原资料集不存在", status_code=404)
            number = await conn.execute("SELECT COALESCE(MAX(version_no), 0) + 1 AS n FROM source_sets WHERE project_id = %s", (project_id,))
            version_no = (await number.fetchone())["n"]
            await conn.execute("INSERT INTO source_sets(id, project_id, version_no, parent_id) VALUES (%s, %s, %s, %s)", (new_set_id, project_id, version_no, old_source_set_id))
            old_sources = await conn.execute("SELECT id FROM sources WHERE source_set_id = %s", (old_source_set_id,))
            source_id_map = {}
            for source in await old_sources.fetchall():
                copied_id = new_id("source")
                source_id_map[source["id"]] = copied_id
                await conn.execute(
                    "INSERT INTO sources(id, source_set_id, title, url, source_type, published_at, excerpt, locator, applicable_species, verified, verification_note) "
                    "SELECT %s, %s, title, url, source_type, published_at, excerpt, locator, applicable_species, verified, verification_note FROM sources WHERE id = %s",
                    (copied_id, new_set_id, source["id"]),
                )
            # 新资料集中的来源编号已变化，复制旧关联时需要换成对应的新来源编号。
            old_links = await conn.execute(
                "SELECT claim_id, source_id, locator, scope FROM claim_evidence WHERE source_set_id = %s AND draft_version_id = %s",
                (old_source_set_id, draft_id),
            )
            for link in await old_links.fetchall():
                await conn.execute(
                    "INSERT INTO claim_evidence(id, project_id, source_set_id, claim_id, source_id, locator, scope, draft_version_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (new_id("evidence"), project_id, new_set_id, link["claim_id"], source_id_map[link["source_id"]], link["locator"], link["scope"], draft_id),
                )
            for addition in additions:
                source_data = addition["source"]
                source_id = await self._insert_source(conn, new_set_id, source_data)
                await conn.execute(
                    "INSERT INTO claim_evidence(id, project_id, source_set_id, claim_id, source_id, locator, scope, draft_version_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (new_id("evidence"), project_id, new_set_id, addition["claim_id"], source_id, addition.get("locator") or source_data.get("locator") or "", addition.get("scope") or "", draft_id),
                )
            await conn.execute("UPDATE manuscript_versions SET source_set_id = %s, check_result = NULL, status = 'draft' WHERE id = %s", (new_set_id, draft_id))
        return new_set_id

    async def list_sources(self, project_id: str, source_set_id: str | None) -> dict[str, Any]:
        """读取项目的指定资料集或最新稿件资料集，以及资料条目和主张关联。"""
        if source_set_id:
            source_set = await self.db.fetch_one("SELECT * FROM source_sets WHERE id = %s", (source_set_id,))
            require(source_set is not None, "source_set_not_found", "资料集不存在", status_code=404)
        else:
            source_set = await self.db.fetch_one(
                "SELECT s.* FROM manuscript_versions m JOIN source_sets s ON s.id = m.source_set_id "
                "WHERE m.project_id = %s ORDER BY m.version_no DESC LIMIT 1",
                (project_id,),
            )
            if not source_set:
                run = await self.db.fetch_one("SELECT 1 FROM workflow_runs WHERE project_id = %s", (project_id,))
                require(run is not None, "project_not_found", "创作任务不存在", status_code=404)
                raise DomainError("source_set_not_found", "尚未创建资料集", status_code=404)
        require(source_set["project_id"] == project_id, "source_set_not_found", "资料集不属于当前任务", status_code=404)
        source_set_id = source_set["id"]
        sources = await self.db.fetch_all("SELECT * FROM sources WHERE source_set_id = %s ORDER BY created_at, id", (source_set_id,))
        evidence = await self.db.fetch_all("SELECT * FROM claim_evidence WHERE source_set_id = %s", (source_set_id,))
        return {**source_set, "sources": sources, "claim_evidence": evidence}

    async def validate_decision(self, conn, task, payload: dict[str, Any]) -> None:
        """
        在待办事务内检查审核是否针对当前稿件和资料版本，并校验所选操作。

        Args:
            conn: 登记决定所用的事务连接。
            task: 当前待办记录。
            payload: 本次操作提交的字段。
        """
        draft_id = payload["draft_version_id"]
        require(task["type"] == "draft_review" and draft_id == task["target_id"],
                "stale_draft_version", "稿件已更新，旧审核决定不能用于新版")
        cursor = await conn.execute(
            "SELECT source_set_id, check_result, claims FROM manuscript_versions WHERE id = %s", (draft_id,)
        )
        manuscript = await cursor.fetchone()
        require(manuscript is not None, "manuscript_not_found", "稿件不存在", status_code=404)
        require(payload["source_set_id"] == manuscript["source_set_id"], "stale_source_set", "资料集已更新，请重新核查")
        action = payload["action"]
        if action == "approve":
            check = manuscript["check_result"]
            require(
                check is not None and check.get("passed") is True and check.get("draft_version_id") == draft_id
                and check.get("source_set_id") == manuscript["source_set_id"],
                "evidence_blocked", "当前稿件和资料未通过核查",
            )
        elif action == "revise":
            require(bool((payload.get("feedback") or "").strip()), "feedback_required", "退回改稿必须填写修改意见", status_code=422)
        elif action == "supplement":
            sources = payload["sources"]
            require(bool(sources), "sources_required", "补证至少需要一条资料", status_code=422)
            claim_ids = {claim["id"] for claim in manuscript["claims"]}
            require(all(item["claim_id"] in claim_ids for item in sources),
                    "sources_required", "请填写当前稿件的主张编号和资料", status_code=422)
