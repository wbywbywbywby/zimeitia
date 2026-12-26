"""
本地模拟模式。

用一个进程运行 API 和后台任务，使用内存检查点、可配置的文字模型、测试发布器及临时文件。
数据只在当前进程内有效。模拟服务与正式服务共用工作流节点，业务记录保存在字典里。
"""

import asyncio
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from langgraph.checkpoint.memory import InMemorySaver

from app.config import Settings, get_settings
from app.core.channels.wechat.service import render_article
from app.core.channels.xiaohongshu.production import prepare_cards
from app.core.errors import DomainError, require
from app.core.graph import build_graph
from app.core.ids import iso_now, new_id, stable_id
from app.core.runner import WorkflowRunner
from app.core.services.evidence import VERIFIED_TYPES
from app.core.services.manuscripts import prepare_draft
from app.core.services.publishing import build_archive, validate_link
from app.infrastructure.models import LocalLLM, build_llm
from app.infrastructure.models.llm import compact_summary
from app.infrastructure.publishers.base import TestPublisher
from app.infrastructure.rendering import CardRenderer
from app.infrastructure.storage import FileStorage


DEMO_BRIEF = {
    "brand_config_version": "demo-v1",
    "column": "科学养宠知识",
    "species": "猫",
    "audience": "第一次养猫的读者",
    "requirements": "第一次带猫出门，航空箱里该放什么",
}


def lookup(records, key):
    """按编号查找模拟数据。"""
    require(key in records, "not_found", "模拟记录不存在，请检查编号或重新创建任务", status_code=404)
    return records[key]


class MockRunner(WorkflowRunner):
    async def _failed(self, project_id, error):
        """
        模拟模式由 process_jobs() 统一记录失败，本方法无需写入数据库。

        Args:
            project_id: 本次创作任务的编号。
            error: 本次执行的错误说明。
        """
        pass


class MockRuntime:
    """单进程演示运行器，API 和工作流共用同一份临时记录。"""

    def __init__(self):
        """
        创建模拟环境，准备临时文件目录、内存记录、工作流及后台协程。
        """
        model_settings = get_settings()
        self.settings = Settings.model_construct(
            operator_keys=model_settings.operator_keys, api_key=model_settings.api_key,
            publisher_provider="test", llm_provider="local",
        )
        self.temp = TemporaryDirectory(prefix="zimeitiai-mock-")
        self.storage = FileStorage(Path(self.temp.name))
        # 文字和图片各自读取模型配置，模拟数据和发布器保留在本地。
        self.llm = build_llm(model_settings)
        self.local_model = LocalLLM()
        self.demo_project_id = None
        self.publisher = TestPublisher()
        self.renderer = CardRenderer.from_settings(model_settings)
        # 每个字典按记录编号索引，项目、稿件和审核记录通过各自的编号关联。
        self.projects = {}
        self.brands = {}
        self.brand_configs = {}
        self.jobs = {}
        self.batches = {}
        self.drafts = {}
        self.sources = {}
        self.tasks = {}
        self.decisions = {}
        self.products = {}
        self.releases = {}
        self.plans = {}
        self.confirmations = {}
        self.publications = {}
        self.assets = {}
        self.services = MockServices(self)
        # 模拟模式使用内存检查点。服务重启后，旧线程无法继续执行。
        self.runner = MockRunner(build_graph(self.services, InMemorySaver()), None)
        self.queue = asyncio.Queue()
        self.worker = asyncio.create_task(self.process_jobs())

    async def close(self):
        """
        等待已入队任务结束，停止后台协程并清理临时文件。
        """
        await self.queue.join()
        self.worker.cancel()
        await asyncio.gather(self.worker, return_exceptions=True)
        await self.renderer.close()
        if hasattr(self.llm, "close"):
            await self.llm.close()
        self.temp.cleanup()

    def enqueue(self, project_id, action, payload=None):
        """
        保存一条模拟任务记录并交给进程内的后台协程。

        Args:
            project_id: 本次创作任务的编号。
            action: 本次操作的名称。
            payload: 恢复时为人工决定，重新预览时为成品组合编号，发布时为发布记录编号。

        Returns:
            可供进度查询使用的任务编号。
        """
        job_id = new_id("job")
        publication = action == "publication"
        self.jobs[job_id] = dict(id=job_id, project_id=project_id, job_type="publication" if publication else "workflow",
                                 status="queued", attempts=0,
                                 payload={"publication_id": payload} if publication else {"action": action})
        self.queue.put_nowait((job_id, payload))
        return job_id

    async def process_jobs(self):
        """
        持续处理模拟任务。

        每次从内存队列取出一个任务，根据操作类型启动、恢复或重新预览。
        执行失败时在项目及任务记录中保存错误，最后通知队列本次处理结束。
        """
        while True:
            # 队列只传编号和执行参数，项目进度由同一份内存记录提供给 API。
            job_id, payload = await self.queue.get()
            job = self.jobs[job_id]
            if job["status"] == "cancelled":
                self.queue.task_done()
                continue
            project = self.projects[job["project_id"]]
            args = (project["id"], project["thread_id"])
            job.update(status="running", attempts=1)
            try:
                action = job["payload"].get("action")
                if job["job_type"] == "publication":
                    await self.services.publishing.execute(payload)
                elif action == "start":
                    await self.runner.start(*args, project["brief"])
                elif action == "restart_preview":
                    await self.runner.restart_preview(*args, payload)
                else:
                    await self.runner.resume(*args, payload)
                job.update(status="succeeded")
            except Exception as exc:
                logging.exception("模拟任务执行失败")
                # 模拟运行没有业务数据库，直接更新内存记录供页面查询。
                job.update(status="failed", last_error=str(exc))
                if job["job_type"] == "workflow":
                    project.update(status="failed", workflow_status="failed", current_stage="workflow_failed",
                                   last_error=str(exc), updated_at=iso_now())
            finally:
                self.queue.task_done()


class MockServices:
    def __init__(self, runtime):
        """
        装配各模拟服务，与工作流和 API 共用同一套内存记录。

        Args:
            runtime: 当前进程的运行环境。
        """
        self.settings = runtime.settings
        self.projects = MockProjects(runtime)
        self.reviews = MockReviews(runtime)
        self.topics = MockTopics(runtime)
        self.manuscripts = MockManuscripts(runtime)
        self.evidence = MockEvidence(runtime)
        self.xhs = MockChannel(runtime, "xhs")
        self.wechat = MockChannel(runtime, "wechat")
        self.publishing = MockPublishing(runtime)


class MockService:
    def __init__(self, runtime):
        """
        保存模拟运行环境，供子类读取和更新共享数据。

        Args:
            runtime: 当前进程的运行环境。
        """
        self.data = runtime

    def project(self, project_id):
        """读取模拟项目。"""
        return lookup(self.data.projects, project_id)

    def records(self, table, project_id):
        """返回模拟存储中的记录集合。"""
        self.project(project_id)
        return [row for row in table.values() if row["project_id"] == project_id]


class MockProjects(MockService):
    async def list_projects(self, brand_ids, status, limit):
        """按品牌范围筛选并返回最近更新的项目摘要。"""
        projects = [
            p for p in self.data.projects.values()
            if (brand_ids is None or p["brand_id"] in brand_ids) and (status is None or p["status"] == status)
        ]
        projects.sort(key=lambda p: (p["updated_at"], p["id"]), reverse=True)
        result = []
        for project in projects[:limit]:
            manuscript = project["latest_manuscript"]
            pending = project["pending_action"]
            result.append(dict(
                id=project["id"], brand_id=project["brand_id"], brand_name=project["brand_name"],
                title=manuscript["title"] if manuscript else project["brief"].get("requirements", project["brand_name"]),
                status=project["status"], current_stage=project["current_stage"],
                pending_action=pending["type"] if pending else None,
                created_at=project["created_at"], updated_at=project["updated_at"],
            ))
        return result

    async def list_brands(self, brand_ids):
        """列出操作人可使用的品牌。"""
        brands = [dict(id=key, name=name) for key, name in self.data.brands.items()
                  if brand_ids is None or key in brand_ids]
        return sorted(brands, key=lambda b: (b["name"], b["id"]))

    async def resource_brand_id(self, resource, resource_id):
        """从模拟记录中查找资源所属项目的品牌。"""
        if resource == "project_id":
            project = self.data.projects.get(resource_id)
        else:
            records = {
                "release_id": self.data.releases, "publication_id": self.data.publications,
                "asset_id": self.data.assets, "job_id": self.data.jobs,
            }
            row = records[resource].get(resource_id)
            project = self.data.projects.get(row["project_id"]) if row else None
        return project["brand_id"] if project else None

    async def create(self, brief, brand_name, brand_id=None):
        """创建一条新的业务记录。"""
        if brand_id:
            brand_name = lookup(self.data.brands, brand_id)
        else:
            brand_id = new_id("brand")
            self.data.brands[brand_id] = brand_name
            if brief.get("pet_appearance"):
                self.data.brand_configs[brand_id] = {"pet_appearances": {brief["species"]: brief["pet_appearance"]}}
        project_id, thread_id = new_id("proj"), new_id("thread")
        now = iso_now()
        self.data.projects[project_id] = dict(
            id=project_id, brand_id=brand_id, brand_name=brand_name, thread_id=thread_id,
            brand_snapshot={"name": brand_name, **self.data.brand_configs.get(brand_id, {})},
            brief=brief, status="queued", current_stage="created", workflow_status="queued",
            pending_action=None, allowed_actions=[], latest_manuscript=None, latest_release=None,
            created_at=now, updated_at=now, last_error=None,
        )
        job_id = self.data.enqueue(project_id, "start")
        return dict(brand_id=brand_id, project_id=project_id, thread_id=thread_id, job_id=job_id, status="queued")

    async def get(self, project_id):
        """读取一条业务记录。"""
        return self.project(project_id)

    async def get_brand_id(self, project_id):
        """
        查看创作项目归属的品牌。

        Args:
            project_id: 本次创作任务的编号。

        Returns:
            当前项目的品牌编号。
        """
        return self.project(project_id)["brand_id"]

    async def get_job(self, job_id):
        """
        按编号查询模拟后台任务。

        Args:
            job_id: 后台任务编号。

        Returns:
            已保存的任务记录，找不到时返回 None。
        """
        return self.data.jobs.get(job_id)

    async def mark_stage(self, project_id, stage):
        """更新记录当前进行到的步骤。"""
        self.project(project_id).update(current_stage=stage, status="running", workflow_status="running",
                                        updated_at=iso_now())

    async def list_accounts(self, project_id, channel=None):
        """列出可用的平台账号。"""
        brand = await self.get_brand_id(project_id)
        return [dict(id=f"{brand}_{key}", name=name, channel=key, brand_id=brand, provider="test", authorized=True)
                for key, name in [("xhs", "小红书测试账号"), ("wechat", "微信公众号测试账号")]
                if channel is None or channel == key]

    async def list_products(self, project_id):
        """列出已生成的渠道成品。"""
        return self.records(self.data.products, project_id)


class MockReviews(MockService):
    async def create_task(self, project_id, task_type, target_id, allowed_actions, payload=None):
        """创建一条人工待办。"""
        task_id = new_id("todo")
        task = dict(id=task_id, task_id=task_id, type=task_type, target_id=target_id,
                    allowed_actions=allowed_actions, status="pending", payload=payload or {}, created_at=iso_now())
        self.data.tasks[task_id] = task
        self.project(project_id).update(pending_action=task, allowed_actions=allowed_actions,
                                        status="awaiting_decision", workflow_status="waiting", current_stage=task_type,
                                        updated_at=iso_now())
        return task

    async def submit(self, project_id, task_id, action, payload, operator_id, validator):
        """
        记录人工决定并安排工作流恢复。

        核对当前待办及允许的动作，原样重复提交时返回之前的结果。

        Args:
            project_id: 本次创作任务的编号。
            task_id: 待办编号，用来定位这一次人工操作。
            action: 本次操作的名称。
            payload: 启动时为空，恢复时为人工决定，重新预览时为成品组合编号。
            operator_id: 由服务端确认的操作人编号。
            validator: 当前业务操作的异步校验函数，可省略。

        Returns:
            决定编号、任务编号、重复标记和接收状态。
        """
        project = self.project(project_id)
        old = self.data.decisions.get(task_id)
        if old:
            require(old["project_id"] == project_id and old["payload"] == payload, "stale_review_task", "待办已处理")
            return dict(decision_id=old["id"], job_id=old["job_id"], duplicate=True, status="already_accepted")
        task = project["pending_action"]
        require(task and task["id"] == task_id, "stale_review_task", "请刷新当前待办")
        require(action in task["allowed_actions"], "action_not_allowed", "当前操作不可用")
        await validator(None, task)
        decision_id = new_id("decision")
        decision = {**payload, "review_task_id": task_id, "decision_id": decision_id,
                    "operator_id": operator_id, "target_id": task["target_id"]}
        job_id = self.data.enqueue(project_id, "resume", decision)
        self.data.decisions[task_id] = dict(id=decision_id, project_id=project_id, review_task_id=task_id,
                                            target_id=task["target_id"], type=task["type"], operator_id=operator_id,
                                            payload=payload, action=action, job_id=job_id, created_at=iso_now())
        task["status"] = "accepted"
        project.update(pending_action=None, allowed_actions=[], status="queued", workflow_status="queued",
                       current_stage=f"resume_{task['type']}", updated_at=iso_now())
        return dict(decision_id=decision_id, job_id=job_id, duplicate=False, status="queued")

    async def history(self, project_id):
        """读取人工操作历史。"""
        return self.records(self.data.decisions, project_id)


class MockTopics(MockService):
    async def propose(self, project_id, brief):
        """生成并保存候选选题。"""
        batches = await self.list_batches(project_id)
        brand = self.project(project_id)["brand_id"]
        titles = [topic["title"] for batch in self.data.batches.values()
                  if self.project(batch["project_id"])["brand_id"] == brand for topic in batch["topics"]]
        number = len(batches) + 1
        # 启动时预置的示例选题不需要调用付费接口。
        model = self.data.local_model if project_id == self.data.demo_project_id and number == 1 else self.data.llm
        candidates = await model.generate_topics(brief, titles, number)
        batch_id = new_id("batch")
        batch = dict(id=batch_id, batch_id=batch_id, project_id=project_id, batch_no=number,
                     topics=[dict(item, id=new_id("topic"), batch_id=batch_id) for item in candidates])
        self.data.batches[batch_id] = batch
        pending = await self.data.services.reviews.create_task(
            project_id, "topic_selection", batch_id, ["select", "regenerate"], {"batch_id": batch_id})
        return dict(topic_batch=batch, selected_topic_id=None, pending_action=pending)

    async def list_batches(self, project_id):
        """列出选题批次。"""
        return self.records(self.data.batches, project_id)

    async def get_topic(self, topic_id, batch_id):
        """读取选题详情。"""
        for topic in lookup(self.data.batches, batch_id)["topics"]:
            if topic["id"] == topic_id:
                return topic
        require(False, "topic_not_in_batch", "请从当前批次选择题目")

    def validator(self, action, payload):
        """构造当前业务流程使用的数据检查函数。"""
        async def validate(_, task):
            """检查请求数据与当前业务状态是否匹配。"""
            require(task["type"] == "topic_selection" and payload["batch_id"] == task["target_id"],
                    "stale_topic_batch", "批次已变化")
            if action == "select":
                await self.get_topic(payload["topic_id"], payload["batch_id"])
        return validate


class MockManuscripts(MockService):
    async def write(self, project_id, brief, topic, source_set_id, parent_id=None, feedback=None):
        """保存一个新的稿件版本。"""
        parent = lookup(self.data.drafts, parent_id) if parent_id else None
        references = self.data.sources[source_set_id]["sources"]
        content = await self.data.llm.write_draft({**brief, "references": references}, topic, feedback, parent)
        content = prepare_draft(content)
        draft = dict(**content, id=new_id("draft"), project_id=project_id,
                     version_no=len(await self.list_versions(project_id)) + 1, parent_id=parent_id,
                     source_set_id=source_set_id, status="draft", check_result=None, created_at=iso_now())
        self.data.drafts[draft["id"]] = draft
        self.project(project_id).update(latest_manuscript=draft, updated_at=iso_now())
        return draft

    async def list_versions(self, project_id):
        """列出稿件版本。"""
        return self.records(self.data.drafts, project_id)

    async def approve(self, project_id, draft_id, source_set_id, check_result, decision):
        """记录审核通过的版本。"""
        draft = lookup(self.data.drafts, draft_id)
        require(draft["check_result"] == check_result and check_result["passed"], "evidence_blocked", "核查未通过")
        draft["status"] = "approved"


class MockEvidence(MockService):
    async def create_initial(self, project_id, brief):
        """创建第一版资料集。"""
        key = new_id("sourceset")
        self.data.sources[key] = dict(id=key, project_id=project_id, version_no=1,
                                      sources=[dict(s, id=new_id("source")) for s in brief.get("references", [])],
                                      claim_evidence=[])
        return key

    async def list_sources(self, source_set_id):
        """列出资料集及资料关联。"""
        return lookup(self.data.sources, source_set_id)

    async def supplement(self, project_id, draft_id, old_id, additions):
        """复制旧资料并加入补充资料。"""
        old = lookup(self.data.sources, old_id)
        key = new_id("sourceset")
        sources = list(old["sources"])
        links = list(old["claim_evidence"])
        for item in additions:
            source = dict(item["source"], id=new_id("source"))
            sources.append(source)
            links.append(dict(id=new_id("evidence"), draft_version_id=draft_id, source_id=source["id"],
                              claim_id=item["claim_id"], locator=item["locator"], scope=item["scope"]))
        self.data.sources[key] = dict(id=key, project_id=project_id, version_no=old["version_no"] + 1,
                                      sources=sources, claim_evidence=links)
        self.data.drafts[draft_id]["source_set_id"] = key
        return key

    async def verify(self, project_id, draft_id, source_set_id, brief):
        """检查稿件主张是否有合格资料支持。"""
        draft = self.data.drafts[draft_id]
        refs = self.data.sources[source_set_id]
        sources = {s["id"]: s for s in refs["sources"]}
        issues, evidence_ids = [], []
        for claim in draft["claims"]:
            if claim["risk"] != "medical":
                continue
            links = [item for item in refs["claim_evidence"]
                     if item["draft_version_id"] == draft_id and item["claim_id"] == claim["id"]]
            if any((sources[item["source_id"]].get("verification_note") or "").strip().startswith("冲突") for item in links):
                issues.append(dict(code="conflicting_evidence", claim_id=claim["id"], message="资料冲突"))
                continue
            verified = []
            for link in links:
                source = sources[link["source_id"]]
                if (source["verified"] and source["source_type"] in VERIFIED_TYPES and source["published_at"]
                        and source["excerpt"] and brief["species"] in source["applicable_species"]):
                    verified.append(link["id"])
            if not verified:
                issues.append(dict(code="missing_verified_veterinary_evidence", claim_id=claim["id"], message="请补充兽医依据"))
            evidence_ids.extend(verified)
        check = dict(id=new_id("check"), draft_version_id=draft_id, source_set_id=source_set_id,
                     passed=not issues, issues=issues, evidence_record_ids=evidence_ids, checked_at=iso_now())
        draft.update(check_result=check, status="blocked" if issues else "checked")
        actions = ["supplement", "revise"] if issues else ["approve", "revise"]
        pending = await self.data.services.reviews.create_task(
            project_id, "draft_review", draft_id, actions,
            dict(draft_version_id=draft_id, source_set_id=source_set_id, check_result=check))
        return dict(check_result=check, pending_action=pending, review_decision=None)

    def validator(self, action, payload):
        """构造当前业务流程使用的数据检查函数。"""
        async def validate(_, task):
            """检查请求数据与当前业务状态是否匹配。"""
            require(task["type"] == "draft_review" and task["target_id"] == payload["draft_version_id"],
                    "stale_draft_version", "稿件已变化")
            draft = self.data.drafts[task["target_id"]]
            require(draft["source_set_id"] == payload["source_set_id"], "stale_source_set", "资料已变化")
            if action == "revise":
                require(bool((payload["feedback"] or "").strip()), "feedback_required", "请填写修改意见", status_code=422)
            if action == "supplement":
                ids = {c["id"] for c in draft["claims"]}
                require(payload["sources"] and all(s["claim_id"] in ids for s in payload["sources"]),
                        "sources_required", "请填写当前稿件的主张编号和资料", status_code=422)
        return validate

class MockChannel(MockService):
    def __init__(self, runtime, channel):
        """
        为指定渠道绑定模拟运行环境。

        Args:
            runtime: 当前进程的运行环境。
            channel: 渠道标识，xhs 表示小红书，wechat 表示公众号。
        """
        super().__init__(runtime)
        self.channel = channel

    def asset(self, product, kind, name, content, **extra):
        """
        将生成的文件写入临时目录，按编号登记素材信息。

        Args:
            product: 当前渠道的成品信息。
            kind: 素材类型。
            name: 素材文件名。
            content: 待保存的文件字节。
            **extra: 额外的素材字段，例如页码和渲染信息。

        Returns:
            文件编号、相对路径、校验值、类型及其他元数据。
        """
        path = f"{product['id']}/{name}"
        checksum = self.data.storage.write_bytes(path, content)
        asset = dict(id=new_id("asset"), project_id=product["project_id"], source_version_id=product["source_version_id"],
                     product_id=product["id"], channel=self.channel, kind=kind, relative_path=path, sha256=checksum,
                     mime_type={"png": "image/png", "md": "text/markdown", "html": "text/html"}[name.split(".")[-1]],
                     **extra)
        self.data.assets[asset["id"]] = asset
        return asset

    async def build(self, project_id, brand_id, brief, approved_version_id, check_result, previous=None):
        """
        使用与正式模式相同的卡片规划和渲染规则，或生成公众号排版稿。

        Args:
            project_id: 本次创作任务的编号。
            brand_id: 品牌编号。
            brief: 创作要求，包含栏目、物种、受众、写作要求等信息。
            approved_version_id: 已批准的稿件版本编号。
            check_result: 与稿件和资料版本对应的核查结果。
            previous: 同一已审版本的上一次结果，重试时复用成功页。

        Returns:
            本次制作的成品、来源版本和临时文件信息。
        """
        draft = self.data.drafts[approved_version_id]
        product_id = new_id("xhspkg" if self.channel == "xhs" else "wechatdoc")
        product = dict(id=product_id, project_id=project_id, source_version_id=approved_version_id,
                       channel=self.channel, version_no=1, status="ready", error=None)
        if self.channel == "xhs":
            require(check_result.get("draft_version_id") == approved_version_id and check_result.get("passed") is True,
                    "unapproved_source", "小红书成品只能读取核查通过的已审版本")
            brand = self.data.projects.get(project_id, {}).get("brand_snapshot", {"name": self.data.brands[brand_id]})
            batch = await prepare_cards(self.data.llm, brief, draft, brand, check_result, previous)
            plan, errors = batch.plan, batch.errors
            images = []
            if previous and previous.get("source_version_id") == approved_version_id:
                product["version_no"] = previous["version_no"] + 1
            for page, card in enumerate(plan["cards"], 1):
                if page in errors:
                    continue
                try:
                    if page in batch.reusable:
                        old = batch.reusable[page]
                        asset = dict(old, id=new_id("asset"), product_id=product_id,
                                     metadata={**old["metadata"], "reused_from_asset_id": old["id"]})
                        self.data.assets[asset["id"]] = asset
                    else:
                        png, metadata = await batch.render(self.data.renderer, card)
                        asset = self.asset(product, "xhs_image", f"page-{page:02d}.png", png,
                                           page_no=page, metadata=metadata, status="ready")
                    images.append(asset)
                except Exception as exc:
                    errors[page] = str(exc)
            failed_pages = sorted(errors)
            if errors:
                product.update(status="failed", error={"failed_pages": failed_pages,
                                                       "reasons": {str(p): errors[p] for p in failed_pages}})
            content = dict(**plan, plan=plan, package_version_id=product_id, images=images,
                           image_ids=[image["id"] for image in images], failed_pages=failed_pages)
        else:
            summary = compact_summary(draft["body"], 120)
            body = draft["body"]
            if check_result["evidence_record_ids"]:
                refs = self.data.sources[draft["source_set_id"]]
                sources = {s["id"]: s for s in refs["sources"]}
                body += "\n\n## 资料依据\n\n"
                for link in refs["claim_evidence"]:
                    if link["id"] in check_result["evidence_record_ids"]:
                        body += f"- {sources[link['source_id']]['title']}（{link['locator']}），适用范围：{link['scope']}\n"
                summary = f"适用物种：{brief['species']}。{summary} 科普不能替代专业兽医诊疗，请及时就医。"
            _, document = render_article(draft["title"], summary, body)
            html = self.asset(product, "wechat_html", "article.html", document.encode())
            md = self.asset(product, "wechat_markdown", "article.md", body.encode())
            content = dict(title=draft["title"], summary=summary, document_version_id=product_id,
                           html_asset_id=html["id"], markdown_asset_id=md["id"], assets=[html, md])
        self.data.products[product_id] = dict(**product, content=content)
        return dict(**product, **content, product_id=product_id)


class MockPublishing(MockService):
    @property
    def storage(self):
        """返回模拟文件存储。"""
        return self.data.storage

    async def prepare_release(self, project_id, source_version_id, xhs_result, wechat_result):
        """创建发布预览组合。"""
        release_id = stable_id("release", source_version_id, xhs_result["product_id"], wechat_result["product_id"])
        release = dict(id=release_id, project_id=project_id, source_version_id=source_version_id,
                       xhs_product_id=xhs_result["product_id"], wechat_product_id=wechat_result["product_id"])
        self.data.releases[release["id"]] = release
        self.project(project_id)["latest_release"] = release
        pending = await self.data.services.reviews.create_task(
            project_id, "release_preview", release["id"], ["manual", "auto"],
            dict(release_id=release["id"], xhs_product_id=release["xhs_product_id"],
                 wechat_product_id=release["wechat_product_id"]))
        return release, pending

    async def preview(self, release_id):
        """
        取出这次预览对应的两种渠道成品，读取公众号 HTML。

        Args:
            release_id: 预览中两份渠道成品的组合编号。

        Returns:
            成品组合、卡片数据和完整公众号文章。
        """
        release = lookup(self.data.releases, release_id)
        xhs = self.data.products[release["xhs_product_id"]]
        wechat = self.data.products[release["wechat_product_id"]]
        html = self.data.assets[wechat["content"]["html_asset_id"]]
        return dict(**release, xhs=dict(**xhs["content"], product_id=xhs["id"], source_version_id=xhs["source_version_id"]),
                    wechat=dict(**wechat["content"], product_id=wechat["id"], source_version_id=wechat["source_version_id"],
                                article_html=self.storage.read_bytes(html["relative_path"]).decode()))

    def validator(self, action, payload):
        """构造当前业务流程使用的数据检查函数。"""
        async def validate(_, task):
            """检查请求数据与当前业务状态是否匹配。"""
            require(task["type"] == "release_preview" and payload["release_id"] == task["target_id"],
                    "stale_release", "请重新预览")
            release = self.data.releases[task["target_id"]]
            expected = [release["xhs_product_id"], release["wechat_product_id"]]
            require(payload["previewed"] and sorted(payload["previewed_product_ids"]) == sorted(expected),
                    "complete_preview_required", "请先预览两份成品")
            channels = payload["channels"]
            require(channels and set(channels) <= {"xhs", "wechat"} and len(channels) == len(set(channels)),
                    "invalid_channels", "发布渠道必须包含 xhs 或 wechat 且不能重复", status_code=422)
            if action == "auto":
                require(payload["confirm"] is True, "explicit_confirmation_required", "自动发布必须明确确认当前成品、渠道和账号")
                account_ids = payload["account_ids"]
                require(set(account_ids) == set(channels), "account_confirmation_required", "每个自动发布渠道都必须明确选择目标账号")
                projects = self.data.services.projects
                brand_id = await projects.get_brand_id(release["project_id"])
                accounts = await projects.list_accounts(release["project_id"])
                for channel in channels:
                    account = next((a for a in accounts if a["id"] == account_ids[channel]
                                    and a["channel"] == channel and a["brand_id"] == brand_id), None)
                    require(account is not None, "invalid_target_account", f"{channel} 目标账号不属于当前品牌")
                    require(account["authorized"] and account["provider"] == self.data.publisher.provider,
                            "platform_authorization_missing", f"{channel} 目标账号未授权，可选择手动导出", status_code=422)
        return validate

    async def create_plan(self, project_id, release_id, decision):
        """保存发布计划，自动发布同时保留确认时的账号和成品快照。"""
        plan_id = new_id("plan")
        auto = decision["action"] == "auto"
        plan = dict(id=plan_id, plan_id=plan_id, project_id=project_id, release_id=release_id,
                    status="confirmed", mode=decision["action"], channels=list(decision["channels"]),
                    account_ids=dict(decision["account_ids"]) if auto else {})
        self.data.plans[plan_id] = plan
        confirmation = None
        if auto:
            release = self.data.releases[release_id]
            confirmation_id = new_id("confirmation")
            plan["confirmation_id"] = confirmation_id
            snapshot = dict(plan, channels=list(plan["channels"]), account_ids=dict(plan["account_ids"]),
                            xhs_product_id=release["xhs_product_id"], wechat_product_id=release["wechat_product_id"])
            confirmation = dict(id=confirmation_id, confirmation_id=confirmation_id, plan_id=plan_id,
                                project_id=project_id, release_id=release_id, valid=True, plan_snapshot=snapshot)
            self.data.confirmations[confirmation_id] = confirmation
        return plan, confirmation

    def _valid_plan(self, plan):
        """检查当前计划及自动发布确认是否仍对应原成品和账号。"""
        if plan["status"] != "confirmed":
            return False
        if plan["mode"] == "manual":
            return True
        confirmation = self.data.confirmations.get(plan["confirmation_id"])
        if not confirmation or not confirmation["valid"] or confirmation["plan_id"] != plan["id"]:
            return False
        snapshot = confirmation["plan_snapshot"]
        release = self.data.releases[plan["release_id"]]
        return (snapshot["channels"] == plan["channels"] and snapshot["account_ids"] == plan["account_ids"]
                and snapshot["xhs_product_id"] == release["xhs_product_id"]
                and snapshot["wechat_product_id"] == release["wechat_product_id"])

    def _update_project_status(self, project_id):
        """只汇总当前计划选择的记录，旧回执不能覆盖重新预览状态。"""
        project = self.project(project_id)
        if project["current_stage"] != "publications_registered":
            return
        plan = self.data.plans[project["plan_id"]]
        selected = [self.data.publications[key] for key in plan["publication_ids"].values()]
        status = "publishing" if plan["mode"] == "auto" else "awaiting_export"
        if all(row["status"] == "succeeded" for row in selected):
            status = "published"
        project.update(status=status, updated_at=iso_now())

    async def register(self, project_id, release_id, plan, confirmation):
        """
        为每个渠道登记记录，自动发布按渠道独立排队。

        Args:
            project_id: 本次创作任务的编号。
            release_id: 预览中两份渠道成品的组合编号。
            plan: 运营已选择的发布方式、渠道和账号。
            confirmation: 自动发布确认信息，手动模式为空。

        Returns:
            按渠道索引的发布记录编号。
        """
        plan = self.data.plans[plan["id"]]
        require(plan["project_id"] == project_id and plan["release_id"] == release_id and self._valid_plan(plan),
                "invalid_publish_plan", "发布计划不存在或已失效")
        if plan["mode"] == "auto":
            require(confirmation and confirmation["id"] == plan["confirmation_id"],
                    "stale_publish_confirmation", "自动发布确认已失效")
        release = self.data.releases[release_id]
        existing = {(row["channel"], row["target_account_id"]): row["id"]
                    for row in self.records(self.data.publications, project_id)
                    if row["release_id"] == release_id and row["status"] not in {"cancelled", "invalidated"}}
        ids = {}
        for channel in plan["channels"]:
            account_id = plan["account_ids"].get(channel)
            if (channel, account_id) in existing:
                ids[channel] = existing[channel, account_id]
                continue
            key = new_id("publication")
            ids[channel] = key
            auto = plan["mode"] == "auto"
            record = dict(id=key, project_id=project_id, release_id=release_id, plan_id=plan["id"],
                          source_version_id=release["source_version_id"], channel=channel, mode=plan["mode"],
                          status="queued" if auto else "pending_export", target_account_id=account_id,
                          manual_url=None, platform_task_id=None, receipt=None, error=None, export_asset_id=None,
                          attempts=0, created_at=iso_now(), updated_at=iso_now())
            self.data.publications[key] = record
            if auto:
                self.data.enqueue(project_id, "publication", key)
        plan["publication_ids"] = ids
        self.project(project_id).update(plan_id=plan["id"], workflow_status="completed",
                                        current_stage="publications_registered")
        self._update_project_status(project_id)
        return ids

    async def get_publication(self, publication_id):
        """读取一条发布记录。"""
        return lookup(self.data.publications, publication_id)

    async def list_publications(self, project_id):
        """列出项目的全部发布记录。"""
        return self.records(self.data.publications, project_id)

    async def get_asset(self, asset_id):
        """读取一条文件记录。"""
        return lookup(self.data.assets, asset_id)

    async def export(self, publication_id, operator_id):
        """生成发布素材包。"""
        record = await self.get_publication(publication_id)
        require(record["status"] in {"pending_export", "awaiting_backfill"}, "export_not_allowed", "当前状态不可导出")
        duplicate = bool(record["export_asset_id"])
        if not duplicate:
            preview = await self.preview(record["release_id"])
            path = f"{publication_id}-{record['channel']}.zip"
            checksum = self.storage.write_bytes(path, build_archive(preview, record, self.storage))
            asset = dict(id=new_id("asset"), project_id=record["project_id"], kind="export",
                         relative_path=path, sha256=checksum, mime_type="application/zip")
            self.data.assets[asset["id"]] = asset
            record.update(status="awaiting_backfill", export_asset_id=asset["id"],
                          exported_by=operator_id, exported_at=iso_now(), updated_at=iso_now())
            self._update_project_status(record["project_id"])
        return dict(publication_id=publication_id, asset=self.data.assets[record["export_asset_id"]],
                    duplicate=duplicate, status=record["status"])

    async def backfill(self, publication_id, url, operator_id):
        """保存手动发布后的链接。"""
        record = await self.get_publication(publication_id)
        require(record["mode"] == "manual" and record["status"] in {"awaiting_backfill", "succeeded"},
                "backfill_not_allowed", "请先导出")
        url = url.strip()
        validate_link(record, url)
        if record["manual_url"] != url:
            record.update(status="succeeded", manual_url=url, backfilled_by=operator_id,
                          backfilled_at=iso_now(), updated_at=iso_now(),
                          receipt={"method": "manual_backfill", "verified_by": operator_id})
            self._update_project_status(record["project_id"])
        return record

    async def execute(self, publication_id):
        """独立执行一个渠道，失败和待核实状态只写入该渠道的记录。"""
        record = await self.get_publication(publication_id)
        require(record["mode"] == "auto", "not_auto_publication", "该记录不是自动发布任务")
        if record["status"] != "queued":
            return record
        plan = self.data.plans[record["plan_id"]]
        channel = record["channel"]
        if not self._valid_plan(plan) or plan["account_ids"].get(channel) != record["target_account_id"]:
            record.update(status="invalidated", error={"code": "validation_failed", "message": "计划或确认已失效"})
        else:
            record.update(status="processing", attempts=record["attempts"] + 1)
            try:
                preview = await self.preview(record["release_id"])
                submitted = await self.data.publisher.submit(channel, record, preview[channel])
                record.update(submitted)
                if record["platform_task_id"]:
                    return await self.refresh_receipt(publication_id)
                record.update(status="result_unknown", error={"message": "平台结果待核实，禁止直接重复发送"})
            except DomainError as exc:
                record.update(status="failed", error={"code": exc.code, "message": exc.message})
            except Exception as exc:
                record.update(status="result_unknown", error={"code": "submit_result_unknown", "message": str(exc)})
        record["updated_at"] = iso_now()
        self._update_project_status(record["project_id"])
        return record

    async def refresh_receipt(self, publication_id):
        """只查询已提交或待核实的回执，避免重复发送。"""
        record = await self.get_publication(publication_id)
        if record["mode"] != "auto" or record["status"] not in {"processing", "result_unknown"}:
            return record
        try:
            result = await self.data.publisher.receipt(record["channel"], record)
            record.update(result, error=None)
            if record["status"] == "result_unknown":
                record["error"] = {"message": "平台结果待核实，禁止直接重复发送"}
        except Exception as exc:
            record.update(status="result_unknown", error={"code": "receipt_check_failed", "message": str(exc)})
        record["updated_at"] = iso_now()
        self._update_project_status(record["project_id"])
        return record

    async def retry_publication(self, publication_id):
        """仅为有效计划中明确失败且未被平台受理的渠道重新排队。"""
        record = await self.get_publication(publication_id)
        require(record["mode"] == "auto" and record["status"] == "failed", "publication_retry_not_allowed",
                "只有明确失败且未获平台受理的渠道可以重试")
        require(not record["platform_task_id"], "receipt_check_required", "平台已受理或结果未知，必须先核对回执")
        require(self._valid_plan(self.data.plans[record["plan_id"]]), "invalid_publish_plan", "发布计划已失效")
        record.update(status="queued", error=None, updated_at=iso_now())
        job_id = self.data.enqueue(record["project_id"], "publication", publication_id)
        self._update_project_status(record["project_id"])
        return dict(publication_id=publication_id, job_id=job_id, status="queued")

    async def request_replan(self, project_id, release_id, reason, operator_id):
        """让旧发布计划失效并重新预览。"""
        require(bool(reason.strip()), "replan_reason_required", "重新预览必须说明内容或账号变化原因", status_code=422)
        project = self.project(project_id)
        require(project["latest_release"] and project["latest_release"]["id"] == release_id
                and project["workflow_status"] == "completed" and project["current_stage"] == "publications_registered",
                "stale_release", "请先完成当前预览")
        plan = self.data.plans[project["plan_id"]]
        plan["status"] = "invalidated"
        if plan["mode"] == "auto":
            self.data.confirmations[plan["confirmation_id"]].update(
                valid=False, invalidated_at=iso_now(), invalidation_reason=reason)
        invalidated = set()
        for record in self.records(self.data.publications, project_id):
            if (record["plan_id"] == plan["id"] and record["mode"] == "auto"
                    and record["status"] in {"queued", "failed"} and not record["platform_task_id"]):
                record.update(status="invalidated", updated_at=iso_now())
                if not record["error"]:
                    record["error"] = {"code": "replan_required", "message": reason}
                invalidated.add(record["id"])
        for job in self.data.jobs.values():
            if job["status"] == "queued" and job["payload"].get("publication_id") in invalidated:
                job["status"] = "cancelled"
        project.update(status="queued", workflow_status="queued", current_stage="reopen_preview", updated_at=iso_now())
        return dict(job_id=self.data.enqueue(project_id, "restart_preview", release_id),
                    release_id=release_id, status="queued")
