from dataclasses import dataclass

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import Settings, get_settings
from app.core.channels.wechat import WechatService
from app.core.channels.xiaohongshu import XiaohongshuService
from app.core.graph import build_graph
from app.core.runner import WorkflowRunner
from app.core.services.container import Services
from app.core.services.evidence import EvidenceService
from app.core.services.manuscripts import ManuscriptService
from app.core.services.projects import ProjectService
from app.core.services.publishing import PublishingService
from app.core.services.reviews import ReviewService
from app.core.services.topics import TopicService
from app.infrastructure.database import Database
from app.infrastructure.jobs import JobQueue
from app.infrastructure.models import LocalLLM, OpenAICompatibleLLM
from app.infrastructure.publishers import build_publisher
from app.infrastructure.rendering import CardRenderer
from app.infrastructure.storage import FileStorage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver


@dataclass
class Runtime:
    settings: Settings
    db: Database
    services: Services
    graph: object
    runner: WorkflowRunner
    jobs: JobQueue
    checkpoint_pool: AsyncConnectionPool
    llm: object
    publisher: object

    async def close(self) -> None:
        """关闭运行时创建的外部连接和资源。"""
        if hasattr(self.llm, "close"):
            await self.llm.close()
        if hasattr(self.publisher, "close"):
            await self.publisher.close()
        await self.checkpoint_pool.close()
        await self.db.close()


async def create_runtime(settings: Settings | None = None, *, setup_checkpoint: bool = True) -> Runtime:
    """根据配置创建数据库、模型、发布器和业务服务。"""
    settings = settings or get_settings()
    db = Database(settings.database_dsn)
    await db.open()
    checkpoint_pool = AsyncConnectionPool(
        conninfo=settings.database_dsn,
        min_size=1,
        max_size=8,
        open=False,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": None},
    )
    await checkpoint_pool.open()
    checkpointer = AsyncPostgresSaver(checkpoint_pool)
    if setup_checkpoint:
        await checkpointer.setup()
    llm = LocalLLM() if settings.llm_provider == "local" else OpenAICompatibleLLM(settings)
    publisher = build_publisher(settings)
    storage = FileStorage(settings.storage_path)
    renderer = CardRenderer(settings.font_path, settings.card_template_path)
    projects = ProjectService(db, settings.publisher_provider)
    reviews = ReviewService(db)
    topics = TopicService(db, llm, reviews)
    manuscripts = ManuscriptService(db, llm)
    evidence = EvidenceService(db, manuscripts, reviews)
    xhs = XiaohongshuService(db, llm, renderer, storage, manuscripts)
    wechat = WechatService(db, storage, manuscripts)
    publishing = PublishingService(db, reviews, xhs, wechat, storage, publisher)
    services = Services(settings, db, projects, reviews, topics, manuscripts, evidence, xhs, wechat, publishing)
    graph = build_graph(services, checkpointer)
    runner = WorkflowRunner(graph, db)
    jobs = JobQueue(db, settings.job_lease_seconds)
    return Runtime(settings, db, services, graph, runner, jobs, checkpoint_pool, llm, publisher)

"""组装数据库、模型、发布器和业务服务，供 API 与 Worker 共用。"""

