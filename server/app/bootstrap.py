"""
正式运行环境的组装模块。

API 和后台 Worker 各自建立一套 Runtime，并通过同一个 PostgreSQL 共享任务。
这里集中管理连接池、模型客户端、发布器、业务服务和已编译的工作流。
"""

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
        """
        按依赖关系释放运行资源。

        先关闭支持 close() 的模型和发布客户端，再关闭检查点池及业务池。
        """
        if hasattr(self.llm, "close"):
            await self.llm.close()
        if hasattr(self.publisher, "close"):
            await self.publisher.close()
        await self.checkpoint_pool.close()
        await self.db.close()


async def create_runtime(settings: Settings | None = None, *, setup_checkpoint: bool = True) -> Runtime:
    """
    为当前进程建立运行环境。

    启动顺序：
        1. 打开业务连接池和独立的检查点连接池。
        2. 根据配置选择文本模型、平台发布器、存储路径和渲染模板。
        3. 组装业务服务，编译工作流，创建执行器和任务队列。

    Args:
        settings: 服务配置。
        setup_checkpoint: 是否执行检查点表的创建与版本检查。

    Returns:
        供 API 或 Worker 复用的 Runtime，退出时由调用方关闭。
    """
    settings = settings or get_settings()
    db = Database(settings.database_dsn)
    await db.open()
    # 检查点需要自动提交和字典形式的查询结果，因此与业务事务使用独立连接池。
    checkpoint_pool = AsyncConnectionPool(
        conninfo=settings.database_dsn,
        min_size=1,
        max_size=8,
        open=False,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": None},
    )
    await checkpoint_pool.open()
    checkpointer = AsyncPostgresSaver(checkpoint_pool)
    # 迁移和正常初始化可以检查检查点表。业务表由 app/migrate.py 另行创建。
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
    # 在进程启动时编译一次。每次执行通过 thread_id 区分任务。
    graph = build_graph(services, checkpointer)
    runner = WorkflowRunner(graph, db)
    jobs = JobQueue(db, settings.job_lease_seconds)
    return Runtime(settings, db, services, graph, runner, jobs, checkpoint_pool, llm, publisher)
