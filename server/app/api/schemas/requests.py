"""
HTTP 请求及操作回执模型。

Pydantic 在调用接口前检查字段类型、必填项和允许值。
项目归属、待办时效和版本一致性由具体业务服务检查。
"""

from datetime import date
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RollbackRequest(InputModel):
    thread_id: str
    stage: Literal["brief", "topics", "draft", "preview", "publications"]


class SourceInput(InputModel):
    title: str = Field(min_length=1, description="资料标题或指南名称")
    url: str | None = Field(default=None, description="原始资料链接；模型生成的链接仍需人工核验")
    source_type: str = Field(description="veterinary_guideline、veterinary_institution、peer_reviewed 或 other")
    published_at: str | None = Field(default=None, description="资料发布或修订日期，ISO 格式")
    excerpt: str = Field(default="", description="支持主张的原文摘录")
    locator: str | None = Field(default=None, description="原文页码、章节、段落或表编号")
    applicable_species: list[str] = Field(default_factory=list, description="明确适用的物种")
    verified: bool = Field(default=False, description="是否已核对原始资料；模型建议资料必须为 false")
    verification_note: str | None = Field(default=None, description="核验说明；以‘冲突’开头表示资料冲突")

    @field_validator("title", "source_type")
    @classmethod
    def required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请填写资料标题和类型")
        return value

    @field_validator("url")
    @classmethod
    def source_url(cls, value: str | None) -> str | None:
        if value:
            parsed = urlparse(value)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or any(c.isspace() for c in value):
                raise ValueError("请输入有效的 HTTP(S) 资料链接")
        return value

    @field_validator("published_at")
    @classmethod
    def source_date(cls, value: str | None) -> str | None:
        if value:
            try:
                if date.fromisoformat(value).isoformat() == value:
                    return value
            except ValueError:
                pass
            raise ValueError("请填写有效日期，格式为 YYYY-MM-DD")
        return value


class BriefInput(InputModel):
    brand_config_version: str = Field(min_length=1)
    species: str = Field(min_length=1)
    pet_appearance: str | None = Field(default=None, min_length=1, max_length=240)
    audience: str = Field(min_length=1)
    requirements: str = Field(min_length=1)
    tone: str = "温和、清楚、不制造焦虑"
    references: list[SourceInput] = Field(default_factory=list)


class EditBrief(InputModel):
    thread_id: str
    brief: BriefInput


class ProjectCreate(InputModel):
    brand_id: str | None = Field(default=None, min_length=1)
    brand_name: str = Field(default="本地宠物品牌", min_length=1)
    brief: BriefInput


# 创建成功只表示任务已入队。project_id 查创作进度，job_id 查一次后台执行。
class ProjectCreated(InputModel):
    brand_id: str
    project_id: str
    thread_id: str
    job_id: str
    status: str


class TopicDecision(InputModel):
    action: Literal["select", "regenerate"]
    batch_id: str
    topic_id: str | None = None


class SupplementInput(InputModel):
    claim_id: str
    source: SourceInput
    locator: str = Field(min_length=1)
    scope: str = Field(min_length=1, description="该证据支持主张的适用范围")


# 三个动作共用版本字段。退稿需说明修改意见，补证需绑定材料与主张。
class DraftDecision(InputModel):
    action: Literal["approve", "revise", "supplement"]
    draft_version_id: str
    source_set_id: str
    feedback: str | None = None
    sources: list[SupplementInput] = Field(default_factory=list)


class RetryDecision(InputModel):
    action: Literal["retry"] = "retry"
    approved_version_id: str


# 预览时核对两份成品编号。自动发布还需明确确认并提供目标账号。
class ReleaseDecision(InputModel):
    action: Literal["manual", "auto"]
    release_id: str
    channels: list[Literal["xhs", "wechat"]]
    previewed: bool
    previewed_product_ids: list[str] = Field(min_length=2, max_length=2)
    confirm: bool = False
    account_ids: dict[str, str] = Field(default_factory=dict)


class BackfillInput(InputModel):
    url: str = Field(min_length=10)


class ReplanInput(InputModel):
    reason: str = Field(min_length=1, description="成品或目标账号变化的原因")


# 重复提交同一决定时，duplicate 标记为真，调用方可继续使用原任务编号。
class DecisionAccepted(InputModel):
    decision_id: str
    job_id: str | None
    duplicate: bool
    status: str
