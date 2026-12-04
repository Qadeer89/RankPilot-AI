"""An AI-written draft of a NEW page or post, waiting for a person to review it.

RankPilot never publishes these by itself: a draft only ever moves to `approved` by a person's explicit action, and publishing is a
separate step that depends on what the project's connected CMS connector can actually do (see docs/AUTO_GROWTH.md)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class ContentDraftStatus(str, enum.Enum):
    needs_review = "needs_review"
    approved = "approved"
    rejected = "rejected"
    published = "published"


class ContentDraft(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "content_drafts"
    __table_args__ = (UniqueConstraint("website_id", "recommendation_id", name="uq_content_draft_recommendation"),)

    website_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("websites.id", ondelete="CASCADE"), nullable=False, index=True)
    recommendation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("growth_recommendations.id", ondelete="SET NULL"), nullable=True)
    keyword: Mapped[str | None] = mapped_column(String(512), nullable=True)
    content_type: Mapped[str] = mapped_column(String(64), default="blog_post", nullable=False)
    title: Mapped[str] = mapped_column(String(600), nullable=False)
    slug: Mapped[str] = mapped_column(String(300), nullable=False)
    meta_description: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    body_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    # Facts the model could not know and a person must fill in or confirm before this is used ("[CONFIRM: ...]" markers, listed).
    open_questions_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    internal_link_suggestions_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[ContentDraftStatus] = mapped_column(Enum(ContentDraftStatus, name="content_draft_status"), default=ContentDraftStatus.needs_review, nullable=False)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set when a pull request carrying this draft was opened on the site's repository (a person still has to merge it).
    pr_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pr_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # For CMS connectors that create a draft document instead of a pull request (Sanity): the document id, followed until a person publishes it.
    external_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Auto-publish lane (opt-in per project, see app/growth/autopublish.py): when it is due, and when it actually went live.
    auto_publish_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutoPublishSetting(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Per-project opt-in for publishing eligible drafts without a person approving each one. OFF unless a person turns it on, with the risks acknowledged."""

    __tablename__ = "auto_publish_settings"

    website_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("websites.id", ondelete="CASCADE"), nullable=False, unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    delay_hours: Mapped[int] = mapped_column(Integer, default=48, nullable=False)
    weekly_limit: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # What goes on the article because an AI draft must not invent them: a byline the owner chooses (never a real person's name by default),
    # the Sanity image asset used as the featured image, and a disclaimer appended to every auto-published article.
    author_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    image_ref: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    disclaimer: Mapped[str] = mapped_column(Text, default="", nullable=False)
    enabled_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
