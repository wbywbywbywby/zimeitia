from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T")


class Items(BaseModel, Generic[T]):
    items: list[T]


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


class Progress(Record):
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


class Publication(Record):
    channel: str
    mode: str
    release_id: str
    status: str
    platform_task_id: str | None
    manual_url: str | None
    receipt: dict | None
    error: dict | None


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
"""定义 API 返回的数据形状，保证不同接口的输出格式一致。"""

