"""
Phase 3 — SQLAlchemy ORM models for myAiVideos.

Replaces the JSON-file based MemoryManager with a proper relational schema.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    false,
    true,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from services.accounts.context import current_workspace


class Base(DeclarativeBase):
    pass


class Plan(Base):
    """A video production plan — replaces active_plans / archive_plans in memory.py."""

    __tablename__ = "plans"

    id: Mapped[str] = mapped_column(String(8), primary_key=True, default=lambda: uuid.uuid4().hex[:6].upper())
    mode: Mapped[str] = mapped_column(String(32))  # creative | reference | trending | baogai
    theme: Mapped[str] = mapped_column(Text, default="")
    reference: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="scripted", index=True)
    style_name: Mapped[str] = mapped_column(String(64), default="")

    scripts: Mapped[Optional[str]] = mapped_column(Text)
    prompts: Mapped[Optional[str]] = mapped_column(Text)
    evaluation: Mapped[Optional[dict]] = mapped_column(JSONB)
    parsed_scripts: Mapped[Optional[list]] = mapped_column(JSONB)
    operation_raw: Mapped[Optional[str]] = mapped_column(Text)
    operation_list: Mapped[Optional[list]] = mapped_column(JSONB)
    notes: Mapped[str] = mapped_column(Text, default="")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    archived: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    # relationships
    jobs: Mapped[list["Job"]] = relationship(back_populates="plan", cascade="all, delete-orphan")
    feedback: Mapped[list["Feedback"]] = relationship(back_populates="plan", cascade="all, delete-orphan")
    videos: Mapped[list["VideoRecord"]] = relationship(back_populates="plan", cascade="all, delete-orphan")


class OperatorStats(Base):
    """Per-character performance tracking — replaces operator_stats in memory.py."""

    __tablename__ = "operator_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    approved: Mapped[int] = mapped_column(Integer, default=0)
    rejected: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str] = mapped_column(Text, default="")


class Feedback(Base):
    """User feedback records — replaces feedback_history in memory.py."""

    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[Optional[str]] = mapped_column(String(8), ForeignKey("plans.id", ondelete="SET NULL"))
    positive: Mapped[bool] = mapped_column(Boolean)
    comment: Mapped[str] = mapped_column(Text, default="")
    operators: Mapped[Optional[list]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    plan: Mapped[Optional["Plan"]] = relationship(back_populates="feedback")


class Job(Base):
    """Async task tracking (video generation, publishing, etc.)."""

    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    plan_id: Mapped[Optional[str]] = mapped_column(String(8), ForeignKey("plans.id", ondelete="SET NULL"))
    job_type: Mapped[str] = mapped_column(String(32), index=True)  # generate | publish | fetch_trending
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued | running | done | failed
    result: Mapped[Optional[dict]] = mapped_column(JSONB)
    error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    progress: Mapped[int] = mapped_column(Integer, default=0)
    progress_stage: Mapped[str] = mapped_column(String(64), default="")
    # (migration 006): 任务作用实体 ID（clip_id / plan_id 等）
    # 用 (target_id, status) 复合索引支持"查活跃任务"防并发预检
    target_id: Mapped[Optional[str]] = mapped_column(String(16), index=True)

    plan: Mapped[Optional["Plan"]] = relationship(back_populates="jobs")


class TrendingTopic(Base):
    """Cached hot topics from various platforms."""

    __tablename__ = "trending_topics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16), index=True)  # douyin | weibo | bilibili
    rank: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text, default="")
    hot_score: Mapped[Optional[float]] = mapped_column(Float)
    extra: Mapped[Optional[dict]] = mapped_column(JSONB)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class PublishRecord(Base):
    """Record of automated publishing to platforms."""

    __tablename__ = "publish_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[Optional[str]] = mapped_column(String(8), ForeignKey("plans.id", ondelete="SET NULL"))
    platform: Mapped[str] = mapped_column(String(16), index=True)  # douyin | bilibili | xiaohongshu
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | published | failed
    video_url: Mapped[str] = mapped_column(Text, default="")
    title: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[Optional[list]] = mapped_column(JSONB)
    error: Mapped[Optional[str]] = mapped_column(Text)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VideoRecord(Base):
    """Generated video registry for feedback loop / batching / viral expansion."""

    __tablename__ = "video_records"

    # New writes only. Never infer a tenant for pre-034 rows during migration.
    workspace_id: Mapped[Optional[str]] = mapped_column(String(16), default=current_workspace, index=True)

    id: Mapped[str] = mapped_column(String(12), primary_key=True, default=lambda: uuid.uuid4().hex[:10].upper())
    plan_id: Mapped[Optional[str]] = mapped_column(String(8), ForeignKey("plans.id", ondelete="SET NULL"))
    chat_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    source: Mapped[str] = mapped_column(String(32), default="manual", index=True)  # manual | batch | daily_batch | variant
    style_name: Mapped[str] = mapped_column(String(64), default="", index=True)
    theme: Mapped[str] = mapped_column(Text, default="")
    title: Mapped[str] = mapped_column(Text, default="")
    narration: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[Optional[list]] = mapped_column(JSONB)
    video_path: Mapped[str] = mapped_column(Text, default="")
    cover_path: Mapped[str] = mapped_column(Text, default="")
    quality_score: Mapped[Optional[float]] = mapped_column(Float)
    is_viral: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    plan: Mapped[Optional["Plan"]] = relationship(back_populates="videos")
    metrics: Mapped[list["VideoMetric"]] = relationship(back_populates="video", cascade="all, delete-orphan")


class VideoMetric(Base):
    """Post-publish metrics snapshot: typed in Feishu ("数据 ...") or imported from a
    platform export. Each import adds a snapshot; readers use the latest per
    (video, platform) -- see services.feedback.queries."""

    __tablename__ = "video_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    video_id: Mapped[str] = mapped_column(String(12), ForeignKey("video_records.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(16), default="", index=True)  # douyin | shipinhao | ... | "" (manual)
    source: Mapped[str] = mapped_column(String(16), default="manual")  # manual | import
    platform_title: Mapped[str] = mapped_column(Text, default="")  # title as published, for re-matching
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    favorites: Mapped[int] = mapped_column(Integer, default=0)
    views: Mapped[int] = mapped_column(Integer, default=0)
    completion_rate: Mapped[Optional[float]] = mapped_column(Float)  # 0-1
    engagement_rate: Mapped[Optional[float]] = mapped_column(Float)  # 0-1
    likes: Mapped[int] = mapped_column(Integer, default=0)
    comments: Mapped[int] = mapped_column(Integer, default=0)
    shares: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)

    video: Mapped["VideoRecord"] = relationship(back_populates="metrics")


class StyleProfile(Base):
    """Persistent style/brand profile — replaces style_profile in memory.py."""

    __tablename__ = "style_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # e.g. "default"
    core_concept: Mapped[str] = mapped_column(Text, default="")
    visual_style: Mapped[str] = mapped_column(Text, default="")
    caption_style: Mapped[str] = mapped_column(Text, default="")
    hook_rule: Mapped[str] = mapped_column(Text, default="")
    video_spec: Mapped[str] = mapped_column(Text, default="")
    operators: Mapped[Optional[list]] = mapped_column(JSONB)
    avoid: Mapped[Optional[list]] = mapped_column(JSONB, default=list)
    user_notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


# ─── v2 schema: storyboard / canvas / skill / memory / llm_calls ───
# Migration: 003_storyboard_split.py
# Keep plans.evaluation JSONB during the compatibility window. New tables store
# clips, frame assets, canvas state, skills, memory, and LLM usage independently.


def _short_id() -> str:
    return uuid.uuid4().hex[:16].upper()


class Storyboard(Base):
    """Storyboard: one video maps to one storyboard."""

    __tablename__ = "storyboards"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    plan_id: Mapped[Optional[str]] = mapped_column(String(8), ForeignKey("plans.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(Text, default="")
    theme: Mapped[str] = mapped_column(Text, default="")
    style_name: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    storyboard_metadata: Mapped[Optional[dict]] = mapped_column("metadata", JSONB)
    anchors: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    clips: Mapped[list["Clip"]] = relationship(back_populates="storyboard", cascade="all, delete-orphan")


class Clip(Base):
    """Addressable video clip for R6 single-segment regeneration."""

    __tablename__ = "clips"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    storyboard_id: Mapped[str] = mapped_column(String(16), ForeignKey("storyboards.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    node_id: Mapped[Optional[str]] = mapped_column(String(16))
    prompt: Mapped[str] = mapped_column(Text, default="")
    kling_prompt: Mapped[str] = mapped_column(Text, default="")
    narration_segment: Mapped[str] = mapped_column(Text, default="")
    duration_sec: Mapped[int] = mapped_column(Integer, default=5)
    video_url: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    model: Mapped[str] = mapped_column(String(64), default="")
    cost_cny: Mapped[float] = mapped_column(Float, default=0.0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Phase P P10（migration 010）：画布节点完整数据组（Phase F 渲染依赖）
    first_frame_url: Mapped[str] = mapped_column(Text, default="")
    tail_frame_url: Mapped[str] = mapped_column(Text, default="")
    cost_breakdown: Mapped[Optional[dict]] = mapped_column(JSONB)
    regen_count: Mapped[int] = mapped_column(Integer, default=0)
    dirty_reason: Mapped[str] = mapped_column(Text, default="")
    blocking_for: Mapped[Optional[list]] = mapped_column(JSONB)
    depends_on: Mapped[Optional[list]] = mapped_column(JSONB)
    # （migration 004）：完整存储 R2.1 SceneShot Pydantic dump。
    # clips 表字段虽多但没覆盖 voice_type / wardrobe_choice / position 嵌套 / key_props 等关键 schema。
    # r_metadata 把 SceneShot.model_dump() 整体落库 → 下游 R3-R7 重生成时能完整复原上下文。
    r_metadata: Mapped[Optional[dict]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    storyboard: Mapped["Storyboard"] = relationship(back_populates="clips")
    frame_assets: Mapped[list["FrameAsset"]] = relationship(back_populates="clip", cascade="all, delete-orphan")


class FrameAsset(Base):
    """First frame, tail frame, cover, reference image, or uploaded asset."""

    __tablename__ = "frame_assets"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    clip_id: Mapped[Optional[str]] = mapped_column(String(16), ForeignKey("clips.id", ondelete="CASCADE"))
    node_id: Mapped[Optional[str]] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    url: Mapped[str] = mapped_column(Text, default="")
    sha256: Mapped[str] = mapped_column(String(64), default="", index=True)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(16), default="generated")
    asset_metadata: Mapped[Optional[dict]] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    clip: Mapped[Optional["Clip"]] = relationship(back_populates="frame_assets")


class CanvasProject(Base):
    """User- or tenant-owned creative canvas project."""

    __tablename__ = "canvas_projects"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    storyboard_id: Mapped[Optional[str]] = mapped_column(String(16), ForeignKey("storyboards.id", ondelete="SET NULL"))
    viewport: Mapped[Optional[dict]] = mapped_column(JSONB)
    project_metadata: Mapped[Optional[dict]] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    nodes: Mapped[list["CanvasNode"]] = relationship(back_populates="project", cascade="all, delete-orphan")
    edges: Mapped[list["CanvasEdge"]] = relationship(back_populates="project", cascade="all, delete-orphan")


class CanvasNode(Base):
    """Canvas node: idea/script/storyboard/frame/clip/skill/memory/render."""

    __tablename__ = "canvas_nodes"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    project_id: Mapped[str] = mapped_column(String(16), ForeignKey("canvas_projects.id", ondelete="CASCADE"), nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    title: Mapped[str] = mapped_column(Text, default="")
    position: Mapped[Optional[dict]] = mapped_column(JSONB)
    size: Mapped[Optional[dict]] = mapped_column(JSONB)
    data: Mapped[Optional[dict]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(32), default="idle", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    project: Mapped["CanvasProject"] = relationship(back_populates="nodes")


class CanvasEdge(Base):
    """Semantic canvas edge such as clip_tail_to_frame."""

    __tablename__ = "canvas_edges"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    project_id: Mapped[str] = mapped_column(String(16), ForeignKey("canvas_projects.id", ondelete="CASCADE"), nullable=False)
    source_node_id: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    target_node_id: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    data: Mapped[Optional[dict]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    project: Mapped["CanvasProject"] = relationship(back_populates="edges")


class CreatorMemory(Base):
    """Long-term creator memory: preferences, avoids, rules, insights, habits."""

    __tablename__ = "creator_memories"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(16), default="global", index=True)
    style_name: Mapped[str] = mapped_column(String(64), default="")
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, default="")
    prompt_rule: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[str] = mapped_column(Text, default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    status: Mapped[str] = mapped_column(String(16), default="proposed", index=True)
    source_ref: Mapped[Optional[dict]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class Skill(Base):
    """Reusable creation skill."""

    __tablename__ = "skills"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(32), default="prompt")
    visibility: Mapped[str] = mapped_column(String(16), default="private", index=True)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    versions: Mapped[list["SkillVersion"]] = relationship(back_populates="skill", cascade="all, delete-orphan")


class CreativeSkill(Base):
    """Product-facing video creation skill used by Phase P."""

    __tablename__ = "creative_skills"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    default_intensity: Mapped[str] = mapped_column(String(32), default="标准增强")
    shot_template_key: Mapped[str] = mapped_column(String(64), default="")
    prompt_director_config_key: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SkillVersion(Base):
    """Versioned runnable definition for a skill."""

    __tablename__ = "skill_versions"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    skill_id: Mapped[str] = mapped_column(String(16), ForeignKey("skills.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    input_schema: Mapped[Optional[dict]] = mapped_column(JSONB)
    output_schema: Mapped[Optional[dict]] = mapped_column(JSONB)
    definition: Mapped[Optional[dict]] = mapped_column(JSONB)
    prompt_template: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    skill: Mapped["Skill"] = relationship(back_populates="versions")


class SkillRun(Base):
    """Skill execution record."""

    __tablename__ = "skill_runs"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    skill_version_id: Mapped[str] = mapped_column(String(16), ForeignKey("skill_versions.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[Optional[str]] = mapped_column(String(16))
    node_id: Mapped[Optional[str]] = mapped_column(String(16))
    input: Mapped[Optional[dict]] = mapped_column(JSONB)
    output: Mapped[Optional[dict]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="success")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    cost_cny: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmCall(Base):
    """LLM usage meter row, written by the Java gateway UsageMeterAspect."""

    __tablename__ = "llm_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    project_id: Mapped[Optional[str]] = mapped_column(String(16))
    node_id: Mapped[Optional[str]] = mapped_column(String(16))
    skill_run_id: Mapped[Optional[str]] = mapped_column(String(16))
    biz_type: Mapped[str] = mapped_column(String(32), default="")
    provider: Mapped[str] = mapped_column(String(32), default="")
    model: Mapped[str] = mapped_column(String(64), default="")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_cny: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="success")
    trace_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    # （migration 004）：failover 链路追溯。
    # status='fallback' 时单字段不足以表达"先调 DeepSeek 超时 → 切 Qwen 5xx → 最后 GLM 成功"。
    # fallback_chain 存 list[{provider, model, status, latency_ms, error}] 完整链路。
    # 常见面试场景"LLM 5xx 怎么处理"必背：这就是证据来源。
    fallback_chain: Mapped[Optional[dict]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class BillingDaily(Base):
    """daily tenant-level billing aggregation."""

    __tablename__ = "billing_daily"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dt: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    total_calls: Mapped[int] = mapped_column(Integer, default=0)
    total_input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    total_output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    total_cost_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=0)
    success_calls: Mapped[int] = mapped_column(Integer, default=0)
    fallback_calls: Mapped[int] = mapped_column(Integer, default=0)
    failed_calls: Mapped[int] = mapped_column(Integer, default=0)
    by_provider: Mapped[Optional[dict]] = mapped_column(JSONB)
    by_biz_type: Mapped[Optional[dict]] = mapped_column(JSONB)
    aggregated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("tenant_id", "dt", name="uq_billing_daily_tenant_dt"),)


class GenerationSession(Base):
    """Phase P P8: one complete video generation session context."""

    __tablename__ = "generation_sessions"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    chat_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    skill_id: Mapped[Optional[str]] = mapped_column(String(64))
    theme: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    locked_character_id: Mapped[Optional[str]] = mapped_column(String(64))
    locked_scene_id: Mapped[Optional[str]] = mapped_column(String(64))
    locked_storyboard_id: Mapped[Optional[str]] = mapped_column(String(16))
    plan_id: Mapped[Optional[str]] = mapped_column(String(8), index=True)
    final_score: Mapped[Optional[int]] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    events: Mapped[list["ClipReviewEvent"]] = relationship(back_populates="session", cascade="all, delete-orphan")


class ClipReviewEvent(Base):
    """Phase P P8: user review event trail for continue / regen / cancel."""

    __tablename__ = "clip_review_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(16), ForeignKey("generation_sessions.id", ondelete="CASCADE"), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    clip_index: Mapped[Optional[int]] = mapped_column(Integer)
    comment: Mapped[str] = mapped_column(Text, default="")
    hints: Mapped[Optional[list]] = mapped_column(JSONB)
    event_metadata: Mapped[Optional[dict]] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    session: Mapped["GenerationSession"] = relationship(back_populates="events")


class FailRecord(Base):
    """Phase P P9: structured failure record with 7 error_code categories."""

    __tablename__ = "fail_records"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[Optional[str]] = mapped_column(
        String(16), ForeignKey("generation_sessions.id", ondelete="SET NULL"), index=True
    )
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    error_code: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    error_message: Mapped[str] = mapped_column(Text, default="")
    suggestion: Mapped[str] = mapped_column(Text, default="")
    event_metadata: Mapped[Optional[dict]] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationState(Base):
    """Per-conversation persistent generation state (replaces in-memory session/globals)."""

    __tablename__ = "conversation_states"

    conversation_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    style_name: Mapped[str] = mapped_column(String(64), default="hot_news_commentary")
    character_key: Mapped[str] = mapped_column(String(64), default="")
    skill_id: Mapped[str] = mapped_column(String(64), default="")
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class WebProject(Base):
    """Round W: Web workbench project tracking generation lifecycle."""

    __tablename__ = "web_projects"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    title: Mapped[str] = mapped_column(Text, default="")
    theme: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(32), default="vertical")
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    conversation_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    storyboard_id: Mapped[Optional[str]] = mapped_column(String(16), index=True)
    last_video_id: Mapped[Optional[str]] = mapped_column(String(16))
    cover_path: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    video_provider: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # Round 2
    workspace_id: Mapped[str] = mapped_column(String(16), default="default", server_default="default", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    events: Mapped[list["WebProjectEvent"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    assets: Mapped[list["WebAsset"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class WebProjectEvent(Base):
    """Round W: Persistent event log for Web project SSE stream & replay."""

    __tablename__ = "web_project_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("web_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    project: Mapped["WebProject"] = relationship(back_populates="events")


class WebAsset(Base):
    """Round W: Opaque asset registry mapping asset_id -> relative path under output_dir."""

    __tablename__ = "web_assets"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    project_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("web_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(32), default="video")
    title: Mapped[str] = mapped_column(Text, default="")
    rel_path: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(64), default="application/octet-stream")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    project: Mapped["WebProject"] = relationship(back_populates="assets")


class Character(Base):
    """User-created character (the presets in config/characters.yaml are read-only examples).

    ``profile`` holds the same sections as characters.yaml: identity / appearance / wardrobe /
    props / voice. ``kind`` is "fictional" or "real_person"; a real person can only be used for
    generation once ``consent`` is recorded.
    """

    __tablename__ = "characters"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    visual_tags: Mapped[str] = mapped_column(Text, default="")
    profile: Mapped[dict] = mapped_column(JSON, default=dict)
    compatible_styles: Mapped[list] = mapped_column(JSON, default=list)
    kind: Mapped[str] = mapped_column(String(16), default="fictional")
    # {"signer": str, "scope": str, "file": str, "confirmed_at": iso str}
    consent: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    source_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    workspace_id: Mapped[str] = mapped_column(String(16), default="default", server_default="default", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class CharacterAsset(Base):
    """Round 2: multi-angle reference image for a character (characters.yaml key)."""

    __tablename__ = "character_assets"
    __table_args__ = (
        Index("ux_character_assets_key_path", "character_key", "path", unique=True),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    character_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # front | three_quarter | side | back | half_body | full_body | expression
    view: Mapped[str] = mapped_column(String(32), default="front")
    # absolute path, or relative to the characters.yaml directory
    path: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(16), default="upload")  # upload | generated | yaml
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # cache of provider-side subject ids, e.g. {"kling": "163"}, to avoid re-creating elements
    provider_element_ids: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ── Workspaces, accounts and monthly usage (migration 018) ───────────────────


class Workspace(Base):
    """One customer. Projects, characters, e-commerce jobs, products and brand kits belong to one."""

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    # None = no monthly limit
    monthly_budget_cny: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    budget_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    disabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserAccount(Base):
    __tablename__ = "user_accounts"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(64), default="")
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    workspace_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("workspaces.id"), nullable=False, index=True
    )
    # platform administrator: manages workspaces, accounts and limits
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    disabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class AuthSession(Base):
    """A signed-in browser. Only the SHA-256 of the token is stored."""

    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UsageCharge(Base):
    """Money a workspace has spent (or has reserved for a run in progress) on paid generation."""

    __tablename__ = "usage_charges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    ref_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    title: Mapped[str] = mapped_column(Text, default="")
    amount_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False, default=0)
    # reserved: estimate held while running; settled: actual cost known
    status: Mapped[str] = mapped_column(String(16), default="reserved")
    user_id: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_usage_charges_ref", "kind", "ref_id"),)


class GraphNode(Base):
    __tablename__ = "graph_nodes"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_graph_node_key"),)

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    workspace_id: Mapped[str] = mapped_column(String(16), index=True)
    key: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))
    # Keep removed nodes and their versions without treating them as current.
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    clip_no: Mapped[Optional[int]] = mapped_column(Integer)
    current_version_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("graph_versions.id", name="fk_graph_current_version", use_alter=True, ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class GraphVersion(Base):
    __tablename__ = "graph_versions"
    __table_args__ = (UniqueConstraint("node_id", "label", name="uq_graph_version_label"),)

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    workspace_id: Mapped[str] = mapped_column(String(16), index=True)
    node_id: Mapped[str] = mapped_column(ForeignKey("graph_nodes.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(128))
    inputs: Mapped[dict] = mapped_column(JSONB, default=dict)
    upstream: Mapped[dict] = mapped_column(JSONB, default=dict)
    cost_cny: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 4))
    score: Mapped[Optional[float]] = mapped_column(Float)
    picked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    note: Mapped[str] = mapped_column(Text, default="")
    file_ref: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GraphEdge(Base):
    __tablename__ = "graph_edges"
    __table_args__ = (
        UniqueConstraint("project_id", "source_node_id", "target_node_id", "kind", name="uq_graph_edge"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    workspace_id: Mapped[str] = mapped_column(String(16), index=True)
    source_node_id: Mapped[str] = mapped_column(ForeignKey("graph_nodes.id", ondelete="CASCADE"))
    target_node_id: Mapped[str] = mapped_column(ForeignKey("graph_nodes.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))


class CostRecord(Base):
    """One paid generation: what was quoted for it and, when the provider reports usage, what it
    really cost. The gap per provider calibrates the unit prices in services/generation/cost.py."""

    __tablename__ = "cost_records"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    workspace_id: Mapped[str] = mapped_column(String(16), index=True)
    project_id: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    conversation_id: Mapped[str] = mapped_column(String(64), default="")
    kind: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(32), index=True)
    model: Mapped[str] = mapped_column(String(64), default="")
    duration_sec: Mapped[int] = mapped_column(Integer, default=0)
    quoted_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    actual_cny: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 4), nullable=True)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class FrameBatch(Base):
    __tablename__ = "frame_batches"
    __table_args__ = (
        UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_frame_request"),
        UniqueConstraint("workspace_id", "project_id", "clip_index", "start_n", name="uq_frame_start"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    input_hash: Mapped[str] = mapped_column(String(64))
    clip_index: Mapped[int] = mapped_column(Integer)
    start_n: Mapped[int] = mapped_column(Integer)
    requested: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    details: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FrameEvaluation(Base):
    __tablename__ = "frame_evaluations"
    __table_args__ = (
        UniqueConstraint("batch_id", "n", "rule_version", name="uq_frame_evaluation"),
        Index("ix_frame_reuse", "workspace_id", "project_id", "input_hash", "content_hash", "rule_version"),
    )

    candidate_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    batch_id: Mapped[str] = mapped_column(ForeignKey("frame_batches.id", ondelete="CASCADE"))
    n: Mapped[int] = mapped_column(Integer)
    input_hash: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    rule_version: Mapped[str] = mapped_column(String(32))
    result: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SelectionEvent(Base):
    """Immutable observation. The report folds events by round, never by preference pair."""
    __tablename__ = "selection_events"
    __table_args__ = (
        UniqueConstraint("workspace_id", "project_id", "event_key", name="uq_selection_event"),
        Index("ix_selection_round", "workspace_id", "project_id", "round_id", "id"),
        Index("ix_selection_report", "workspace_id", "stage", "created_at"),
        Index("ix_selection_view", "workspace_id", "project_id", "presentation_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    clip_index: Mapped[int] = mapped_column(Integer)
    event_key: Mapped[str] = mapped_column(String(64))
    round_id: Mapped[str] = mapped_column(String(64))
    presentation_id: Mapped[str] = mapped_column(String(64))
    stage: Mapped[str] = mapped_column(String(8))
    kind: Mapped[str] = mapped_column(String(18))
    source: Mapped[str] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    rule_version: Mapped[str] = mapped_column(Text)
    blind: Mapped[bool] = mapped_column(Boolean)
    chosen: Mapped[Optional[int]] = mapped_column(Integer)
    recommended: Mapped[Optional[int]] = mapped_column(Integer)
    exclusion: Mapped[str] = mapped_column(String(32))
    elapsed_ms: Mapped[Optional[int]] = mapped_column(Integer)
    cost: Mapped[float] = mapped_column(Float)
    measured: Mapped[float] = mapped_column(Float)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TakeBatch(Base):
    """One confirmed video purchase. Its quote, attempt receipts and settlement stay together."""
    __tablename__ = "take_batches"
    __table_args__ = (
        UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_take_request"),
        Index("ix_take_project", "workspace_id", "project_id", "clip_index", "created_at"),
        Index("ix_take_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    clip_index: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    quote: Mapped[dict] = mapped_column(JSONB)
    receipts: Mapped[list] = mapped_column(JSONB)
    outcome: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ApprovalPolicy(Base):
    __tablename__ = "approval_policies"
    workspace_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    stage: Mapped[str] = mapped_column(String(8), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(12))
    settings: Mapped[dict] = mapped_column(JSONB)
    binding: Mapped[dict] = mapped_column(JSONB)
    reason: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ApprovalAudit(Base):
    """Immutable decisions, inspections and policy changes, retained after a policy is disabled."""
    __tablename__ = "approval_audit"
    __table_args__ = (
        UniqueConstraint("workspace_id", "stage", "event_key", name="uq_approval_event"),
        Index("ix_approval_audit", "workspace_id", "stage", "kind", "id"),
        Index("ix_approval_project", "workspace_id", "project_id", "clip_index", "stage", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    stage: Mapped[str] = mapped_column(String(8))
    project_id: Mapped[Optional[str]] = mapped_column(String(16))
    clip_index: Mapped[Optional[int]] = mapped_column(Integer)
    event_key: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(Integer)
    sampled: Mapped[bool] = mapped_column(Boolean)
    details: Mapped[dict] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SceneBranch(Base):
    """The only mutable pointer in an arrangement. No shared current take."""
    __tablename__ = "scene_branches"
    __table_args__ = (
        UniqueConstraint("workspace_id", "project_id", "creation_key", name="uq_scene_creation"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    creation_key: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(80))
    parent_id: Mapped[Optional[str]] = mapped_column(String(16))
    parent_revision: Mapped[Optional[int]] = mapped_column(Integer)
    head: Mapped[int] = mapped_column(Integer)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    chosen: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    meta_version: Mapped[int] = mapped_column(Integer, server_default="0")


class SceneBranchEvent(Base):
    """Lifecycle actions are independent of content revisions and billing."""
    __tablename__ = "scene_branch_events"
    __table_args__ = (
        UniqueConstraint("branch_id", "request_id", name="uq_branch_event_request"),
        Index("ix_branch_events", "workspace_id", "project_id", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(String(16))
    branch_id: Mapped[str] = mapped_column(ForeignKey("scene_branches.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(24))
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SceneRevision(Base):
    """Append-only edit history, including frozen take pointers and a checkable projection."""
    __tablename__ = "scene_revisions"
    __table_args__ = (
        UniqueConstraint("branch_id", "request_id", name="uq_scene_request"),
        Index("ix_scene_history", "workspace_id", "project_id", "branch_id", "revision"),
    )
    branch_id: Mapped[str] = mapped_column(ForeignKey("scene_branches.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(String(16))
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(24))
    actor: Mapped[str] = mapped_column(String(64))
    undo_to: Mapped[Optional[int]] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    projection: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SceneOrder(Base):
    """One confirmation and its durable action journal, scoped to an immutable revision."""
    __tablename__ = "scene_orders"
    __table_args__ = (
        UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_scene_order_request"),
        Index("ix_scene_orders", "workspace_id", "project_id", "branch_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(String(16))
    branch_id: Mapped[str] = mapped_column(ForeignKey("scene_branches.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    quote: Mapped[dict] = mapped_column(JSONB)
    actions: Mapped[list] = mapped_column(JSONB)
    outcome: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SceneComparison(Base):
    """Append-only cross-mode A/B human decisions. Isolated from 4b selection_events and 4d."""
    __tablename__ = "scene_comparisons"
    __table_args__ = (
        UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_scene_comparison_request"),
        Index("ix_scene_comparisons", "workspace_id", "project_id", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    scope: Mapped[str] = mapped_column(String(16))
    scene_id: Mapped[Optional[str]] = mapped_column(String(64))
    left_branch_id: Mapped[str] = mapped_column(ForeignKey("scene_branches.id", ondelete="CASCADE"))
    left_revision: Mapped[int] = mapped_column(Integer)
    right_branch_id: Mapped[str] = mapped_column(ForeignKey("scene_branches.id", ondelete="CASCADE"))
    right_revision: Mapped[int] = mapped_column(Integer)
    presentation_id: Mapped[str] = mapped_column(String(64))
    comparison_hash: Mapped[str] = mapped_column(String(64))
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    choice: Mapped[str] = mapped_column(String(16))
    chosen_branch_id: Mapped[Optional[str]] = mapped_column(String(16))
    chosen_revision: Mapped[Optional[int]] = mapped_column(Integer)
    display_order: Mapped[list] = mapped_column(JSONB)
    checklist: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    diff: Mapped[dict] = mapped_column(JSONB)
    left_snapshot: Mapped[dict] = mapped_column(JSONB)
    right_snapshot: Mapped[dict] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Experiment(Base):
    """Stage 6a publish experiment with frozen baseline cut evidence and 3 sibling draft branches."""
    __tablename__ = "experiments"
    __table_args__ = (
        UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_experiment_request"),
        Index("ix_experiments_scope", "workspace_id", "project_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    preview_hash: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    parent_branch_id: Mapped[str] = mapped_column(ForeignKey("scene_branches.id", ondelete="CASCADE"))
    parent_revision: Mapped[int] = mapped_column(Integer)
    source_revision: Mapped[Optional[int]] = mapped_column(Integer)
    final_asset_id: Mapped[Optional[str]] = mapped_column(String(16))
    final_sha256: Mapped[Optional[str]] = mapped_column(String(64))
    platform: Mapped[str] = mapped_column(String(32))
    account: Mapped[str] = mapped_column(String(80))
    traffic_type: Mapped[str] = mapped_column(String(16))
    window_hours: Mapped[int] = mapped_column(Integer)
    primary_metric: Mapped[str] = mapped_column(String(32))
    rule_version: Mapped[str] = mapped_column(String(32))
    baseline_snapshot: Mapped[dict] = mapped_column(JSONB)
    summary: Mapped[dict] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExperimentVariant(Base):
    """One arm (R control or A/B/C draft) of a publish experiment."""
    __tablename__ = "experiment_variants"
    __table_args__ = (
        UniqueConstraint("experiment_id", "label", name="uq_experiment_variant_label"),
        Index("ix_experiment_variants_scope", "workspace_id", "project_id", "experiment_id"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"))
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(4))
    is_control: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    branch_id: Mapped[str] = mapped_column(ForeignKey("scene_branches.id", ondelete="CASCADE"))
    branch_revision: Mapped[int] = mapped_column(Integer)
    factor: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(120))
    intentional_changes: Mapped[list] = mapped_column(JSONB)
    input_diffs: Mapped[list] = mapped_column(JSONB)
    cascade_redos: Mapped[list] = mapped_column(JSONB)
    reused_items: Mapped[list] = mapped_column(JSONB)
    pending_outputs: Mapped[list] = mapped_column(JSONB)
    bgm_intent: Mapped[Optional[dict]] = mapped_column(JSONB)
    diff_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExperimentBatch(Base):
    """Stage 6b batch quote confirmation, atomic parent reservation, and sequential A/B/C execution."""
    __tablename__ = "experiment_batches"
    __table_args__ = (
        UniqueConstraint("workspace_id", "project_id", "request_id", name="uq_experiment_batch_request"),
        Index("ix_experiment_batches_scope", "workspace_id", "project_id", "experiment_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"))
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    quote_id: Mapped[str] = mapped_column(String(64))
    input_hash: Mapped[str] = mapped_column(String(64))
    rule_version: Mapped[str] = mapped_column(String(32))
    rate_version: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24), default="queued", server_default="queued")
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    total_limit_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    confirmed_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    settled_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=Decimal("0"), server_default="0")
    unverified_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=Decimal("0"), server_default="0")
    released_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=Decimal("0"), server_default="0")
    usage_charge_id: Mapped[Optional[int]] = mapped_column(ForeignKey("usage_charges.id", ondelete="SET NULL"))
    quote_snapshot: Mapped[dict] = mapped_column(JSONB)
    outcome: Mapped[dict] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ExperimentBatchAction(Base):
    """Deduplicated action-level ledger entry owned by a single billing arm within an ExperimentBatch."""
    __tablename__ = "experiment_batch_actions"
    __table_args__ = (
        UniqueConstraint("batch_id", "action_key", name="uq_experiment_batch_action_key"),
        Index("ix_experiment_batch_actions_scope", "workspace_id", "project_id", "batch_id", "seq"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    batch_id: Mapped[str] = mapped_column(ForeignKey("experiment_batches.id", ondelete="CASCADE"))
    workspace_id: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id", ondelete="CASCADE"))
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"))
    action_key: Mapped[str] = mapped_column(String(120))
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(24))
    owner_label: Mapped[str] = mapped_column(String(4))
    consumers: Mapped[list] = mapped_column(JSONB)
    target_node: Mapped[str] = mapped_column(String(120))
    order_id: Mapped[Optional[str]] = mapped_column(ForeignKey("scene_orders.id", ondelete="SET NULL"))
    task_id: Mapped[Optional[str]] = mapped_column(String(120))
    state: Mapped[str] = mapped_column(String(24), default="ready", server_default="ready")
    limit_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    settled_cny: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 4))
    unverified_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=Decimal("0"), server_default="0")
    released_cny: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=Decimal("0"), server_default="0")
    receipt: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ExperimentPublication(Base):
    """Manual registration, bound to immutable delivery bytes, never to the branch head."""
    __tablename__ = "experiment_publications"
    __table_args__ = (
        UniqueConstraint("workspace_id", "platform", "account", "item_id", name="uq_publication_item"),
        Index("ix_publications_experiment", "experiment_id", "label"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"))
    workspace_id: Mapped[str] = mapped_column(String(16))
    label: Mapped[str] = mapped_column(String(4))
    platform: Mapped[str] = mapped_column(String(32))
    account: Mapped[str] = mapped_column(String(80))
    item_id: Mapped[Optional[str]] = mapped_column(String(160))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20))
    version: Mapped[int] = mapped_column(Integer)
    binding_version: Mapped[int] = mapped_column(Integer)
    manifest: Mapped[dict] = mapped_column(JSONB)
    details: Mapped[dict] = mapped_column(JSONB)


class ExperimentAudit(Base):
    """Replayable command receipt and immutable record of publication and evidence changes."""
    __tablename__ = "experiment_audit"
    __table_args__ = (
        UniqueConstraint("experiment_id", "request_id", name="uq_experiment_audit_request"),
        Index("ix_experiment_audit_scope", "experiment_id", "operation", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"))
    request_id: Mapped[str] = mapped_column(String(80))
    request_hash: Mapped[str] = mapped_column(String(64))
    operation: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExperimentMetric(Base):
    """Cumulative observations live outside legacy VideoMetric and all viral/approval denominators."""
    __tablename__ = "experiment_metrics"
    __table_args__ = (
        UniqueConstraint("publication_id", "binding_version", "observed_at", "revision", name="uq_experiment_metric_rev"),
        Index("ix_experiment_metric_import", "experiment_id", "import_id"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"))
    publication_id: Mapped[str] = mapped_column(ForeignKey("experiment_publications.id", ondelete="CASCADE"))
    binding_version: Mapped[int] = mapped_column(Integer)
    import_id: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(Integer)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observed_source: Mapped[str] = mapped_column(String(48))
    line_no: Mapped[int] = mapped_column(Integer)
    metrics: Mapped[dict] = mapped_column(JSONB)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExperimentReport(Base):
    """The report is immutable. Approval is a revocable view of that same evidence."""
    __tablename__ = "experiment_reports"
    __table_args__ = (
        UniqueConstraint("experiment_id", "evidence_hash", name="uq_experiment_report_evidence"),
        Index("ix_report_owner", "workspace_id", "actor", "approval"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=_short_id)
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"))
    workspace_id: Mapped[str] = mapped_column(String(16))
    evidence_hash: Mapped[str] = mapped_column(String(64))
    report: Mapped[dict] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(64))
    invalidated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    approval: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    scope: Mapped[Optional[dict]] = mapped_column(JSONB)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# Stage 7a. Commercial intake never creates generation jobs or usage charges.
class MerchantProfile(Base):
    __tablename__ = "merchant_profiles"

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    profile: Mapped[dict] = mapped_column(JSONB)
    brand_digest: Mapped[str] = mapped_column(String(64))


class CommercialOrder(Base):
    __tablename__ = "commercial_orders"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_commercial_order_scope"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("merchant_profiles.workspace_id"))
    revision: Mapped[int] = mapped_column(Integer)
    profile_revision: Mapped[int] = mapped_column(Integer)
    profile: Mapped[dict] = mapped_column(JSONB)
    brand_digest: Mapped[str] = mapped_column(String(64))
    product_digest: Mapped[str] = mapped_column(String(64))
    fields: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AssetGrant(Base):
    __tablename__ = "asset_grants"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "order_id"], ["commercial_orders.workspace_id", "commercial_orders.id"]),
        Index("ix_grant_scope", "workspace_id", "order_id"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    order_id: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(100))
    terms: Mapped[dict] = mapped_column(JSONB)
    withdrawals: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MerchantRequest(Base):
    """Append-only revision receipts. Store the changed entity, never the entire catalogue."""
    __tablename__ = "merchant_requests"
    __table_args__ = (
        UniqueConstraint("workspace_id", "actor_id", "request_id", name="uq_merchant_replay"),
        UniqueConstraint("workspace_id", "entity_id", "revision", name="uq_merchant_revision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("merchant_profiles.workspace_id"))
    actor_id: Mapped[str] = mapped_column(String(16))
    request_id: Mapped[str] = mapped_column(String(64))
    digest: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(Integer)
    event: Mapped[str] = mapped_column(String(100))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BriefVersion(Base):
    """One append-only draft, acknowledgement or withdrawal per order version."""
    __tablename__ = "brief_versions"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "order_id"], ["commercial_orders.workspace_id", "commercial_orders.id"]),
        UniqueConstraint("workspace_id", "actor_id", "request_id", name="uq_brief_request"),
    )

    workspace_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(16))
    request_id: Mapped[str] = mapped_column(String(64))
    digest: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(12))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CommercialSource(Base):
    """Immutable media and provenance. A workspace never borrows a second shop's job."""
    __tablename__ = "commercial_sources"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "order_id", "brief_version"],
                             ["brief_versions.workspace_id", "brief_versions.order_id", "brief_versions.version"]),
        UniqueConstraint("workspace_id", "order_id", "fingerprint", name="uq_source_content"),
        UniqueConstraint("workspace_id", "order_id", "id", name="uq_source_scope"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    order_id: Mapped[str] = mapped_column(String(16))
    brief_version: Mapped[int] = mapped_column(Integer)
    project_id: Mapped[str] = mapped_column(ForeignKey("web_projects.id"), unique=True)
    job_id: Mapped[str] = mapped_column(Text)
    fingerprint: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DeliveryVersion(Base):
    """An internal draft, never a client approval."""
    __tablename__ = "delivery_versions"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "order_id", "source_id"],
                             ["commercial_sources.workspace_id", "commercial_sources.order_id", "commercial_sources.id"]),
        ForeignKeyConstraint(["workspace_id", "order_id", "parent_version"],
                             ["delivery_versions.workspace_id", "delivery_versions.order_id", "delivery_versions.version"]),
    )
    workspace_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    parent_version: Mapped[Optional[int]] = mapped_column(Integer)
    source_id: Mapped[str] = mapped_column(String(16), unique=True)
    media_sha256: Mapped[str] = mapped_column(String(64))
    timeline_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CommercialEvent(Base):
    """One receipt per confirmed request, even when another user already imported the source."""
    __tablename__ = "commercial_events"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "order_id", "source_id"],
                             ["commercial_sources.workspace_id", "commercial_sources.order_id", "commercial_sources.id"]),
    )
    workspace_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(16))
    source_id: Mapped[str] = mapped_column(String(16))
    digest: Mapped[str] = mapped_column(String(64))
    event: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReviewRound(Base):
    """One frozen delivery, one invited reviewer, one atomic feedback batch."""
    __tablename__ = "review_rounds"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "order_id", "version"],
                             ["delivery_versions.workspace_id", "delivery_versions.order_id", "delivery_versions.version"]),
        UniqueConstraint("workspace_id", "actor_id", "request_id"),
        Index("ix_review_order", "workspace_id", "order_id"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(16))
    order_id: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[str] = mapped_column(String(16))
    request_id: Mapped[str] = mapped_column(String(64))
    reviewer: Mapped[str] = mapped_column(String(64))
    invite_hash: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[Optional[str]] = mapped_column(String(16))
    feedback: Mapped[Optional[dict]] = mapped_column(JSONB)


class ReviewSession(Base):
    __tablename__ = "review_sessions"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    round_id: Mapped[str] = mapped_column(ForeignKey("review_rounds.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
