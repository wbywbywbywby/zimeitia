"""
查询、发布和错误响应模型。

各接口在路由声明中指定 response_model。列表统一使用 items，项目进度包含待办和版本摘要。
"""

from datetime import datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T")


class Items(BaseModel, Generic[T]):
    items: list[T]


class Brand(BaseModel):
    id: str
    name: str


class ProjectSummary(BaseModel):
    id: str
    brand_id: str
    brand_name: str
    title: str
    current_stage: str
    status: str
    pending_action: str | None
    created_at: datetime
    updated_at: datetime


class Record(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str


class Task(Record):
    type: str
    target_id: str
    allowed_actions: list[str]


class Draft(Record):
    version_no: int
    source_set_id: str
    title: str
    status: str
    parent_id: str | None
    check_result: dict | None


class Manuscript(Draft):
    body: str
    claims: list[dict]


class Release(Record):
    source_version_id: str
    xhs_product_id: str
    wechat_product_id: str


class NodeStats(BaseModel):
    node: str
    duration_ms: float
    tokens: int
    incomplete: bool


# 进度页通过 pending_action 和 allowed_actions 确定当前能提交什么操作。
class Progress(Record):
    stream_text: str
    node_stats: list[NodeStats]
    rollback_stages: list[str]
    brand_id: str
    thread_id: str
    current_stage: str
    status: str
    pending_action: Task | None
    allowed_actions: list[str]
    latest_manuscript: Draft | None
    latest_release: Release | None


class Topic(Record):
    title: str
    angle: str
    reason: str


class Batch(Record):
    batch_no: int
    topics: list[Topic]


class SourceSet(Record):
    version_no: int
    sources: list[dict]
    claim_evidence: list[dict]


class Review(Record):
    review_task_id: str
    operator_id: str
    action: str
    target_id: str


class Product(Record):
    channel: str
    version_no: int
    source_version_id: str
    status: str
    error: dict | None


class Account(BaseModel):
    id: str
    brand_id: str
    name: str
    channel: str
    authorized: bool
    provider: str


class Job(Record):
    job_type: str
    status: str
    attempts: int


# 单个渠道的发布状态。手动回填链接和平台任务号分别对应不同发布方式。
class Publication(Record):
    channel: str
    mode: str
    release_id: str
    status: str
    platform_task_id: str | None
    manual_url: str | None
    receipt: dict | None
    error: dict | None


# 同一 release_id 下的两份渠道成品，供运营核对发布内容。
class Preview(Release):
    xhs: dict
    wechat: dict


class Export(BaseModel):
    asset: Record
    publication_id: str
    download_url: str
    duplicate: bool
    status: str | None = None


class Queued(BaseModel):
    model_config = ConfigDict(extra="allow")
    job_id: str
    status: str


class Failure(BaseModel):
    code: str
    message: str
    details: dict | None = None


class ErrorResponse(BaseModel):
    error: Failure
