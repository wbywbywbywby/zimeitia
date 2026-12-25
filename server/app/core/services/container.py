"""
业务服务集合。

bootstrap.py 创建各个服务后把它们装入 Services，API 依赖和 LangGraph 节点通过这个对象访问服务。
"""

from dataclasses import dataclass

from app.config import Settings
from app.core.channels.wechat import WechatService
from app.core.channels.xiaohongshu import XiaohongshuService
from app.core.services.evidence import EvidenceService
from app.core.services.manuscripts import ManuscriptService
from app.core.services.projects import ProjectService
from app.core.services.publishing import PublishingService
from app.core.services.reviews import ReviewService
from app.core.services.topics import TopicService
from app.infrastructure.database import Database


@dataclass
class Services:
    settings: Settings
    db: Database
    projects: ProjectService
    reviews: ReviewService
    topics: TopicService
    manuscripts: ManuscriptService
    evidence: EvidenceService
    xhs: XiaohongshuService
    wechat: WechatService
    publishing: PublishingService
