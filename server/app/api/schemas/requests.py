from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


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


class BriefInput(InputModel):
    brand_config_version: str = Field(min_length=1)
    column: Literal["科学养宠知识", "宠物健康科普", "宠物行为与训练", "宠物营养与饮食", "宠物用品与产品测评", "宠物生活方式", "宠物行业动态"]
    species: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    requirements: str = Field(min_length=1)
    tone: str = "温和、清楚、不制造焦虑"
    references: list[SourceInput] = Field(default_factory=list)


class ProjectCreate(InputModel):
    brand_id: str | None = Field(default=None, min_length=1)
    brand_name: str = Field(default="本地宠物品牌", min_length=1)
    brief: BriefInput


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


class DraftDecision(InputModel):
    action: Literal["approve", "revise", "supplement"]
    draft_version_id: str
    source_set_id: str
    feedback: str | None = None
    sources: list[SupplementInput] = Field(default_factory=list)


class RetryDecision(InputModel):
    action: Literal["retry"] = "retry"
    approved_version_id: str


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


class DecisionAccepted(InputModel):
    decision_id: str
    job_id: str | None
    duplicate: bool
    status: str
"""定义客户端提交的数据形状，并在进入业务逻辑前检查格式。"""

