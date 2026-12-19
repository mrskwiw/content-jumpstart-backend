"""
Post model for generated content.
"""

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from backend.database import Base
from backend.models.mixins import SoftDeleteMixin


class Post(Base, SoftDeleteMixin):
    """Generated social media post"""

    __tablename__ = "posts"

    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False, index=True)
    run_id = Column(String, ForeignKey("runs.id"), nullable=False, index=True)
    content = Column(Text, nullable=False)
    template_id = Column(String)
    template_name = Column(String)
    variant = Column(Integer)  # Template variant number
    word_count = Column(Integer)
    readability_score = Column(Float)
    has_cta = Column(Boolean)
    status = Column(String, nullable=False, default="approved")  # approved, flagged
    flags = Column(JSON)  # Array of flag strings (e.g., ["too_short", "missing_cta"])
    target_platform = Column(String)  # linkedin, twitter, facebook, blog
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Token usage tracking (for individual post generation)
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    cache_read_tokens = Column(Integer, nullable=True)
    cost_usd = Column(Float, nullable=True)  # Cost for this specific post

    # Twitter/X share copy for blog posts (≤280 chars, [YOUR_BLOG_URL] placeholder)
    twitter_share_copy = Column(String(280), nullable=True)

    # True when the generator exhausted all QA retries and saved an [ERROR:…] stub.
    # Placeholder posts are excluded from exports and deliverables.
    is_placeholder = Column(Boolean, nullable=True, default=False)

    # COMPLIANCE-01: snapshot of the AI draft as generated (set at generation and
    # regeneration, never by user edits). A post published still identical to it —
    # after normalising whitespace and case — is disclosed as AI-generated; an edited
    # one is not. NULL on posts created before this column (treated as unedited).
    ai_draft_content = Column(Text, nullable=True)

    # MEDIA-WIZARD-01: the chosen visual (a MediaAsset id, plain string like the
    # other media links). Scheduling uses it when no media_url is given.
    media_asset_id = Column(String, nullable=True)

    # MEDIA-WIZARD-02: "image" for an image post (the image is the content, the
    # caption optional); NULL/"text" for a text post. image_prompt is the prompt
    # written with the post, reused by the Visuals step.
    post_format = Column(String, nullable=True)
    image_prompt = Column(Text, nullable=True)
    # MEDIA-FOLLOWUPS: alt text for the post's visual (defaults from image_prompt).
    image_alt_text = Column(Text, nullable=True)

    # Relationships (using fully qualified paths to avoid conflicts with Pydantic models in src.models)
    project = relationship("backend.models.project.Project", back_populates="posts")
    run = relationship("backend.models.run.Run", back_populates="posts")

    # Composite indexes for common query patterns
    __table_args__ = (
        # Most common filter combinations
        Index("ix_posts_project_status", "project_id", "status"),
        Index("ix_posts_status_created", "status", "created_at"),
        Index("ix_posts_platform_status", "target_platform", "status"),
        # Template name for ILIKE searches
        Index("ix_posts_template_name", "template_name"),
        # Word count for range queries
        Index("ix_posts_word_count", "word_count"),
        # Readability score for range queries
        Index("ix_posts_readability", "readability_score"),
        # Cursor pagination index (Week 3 optimization)
        # Enables O(1) performance for deep pagination
        Index("ix_posts_created_at_id", "created_at", "id", postgresql_using="btree"),
        {"extend_existing": True},
    )

    def __repr__(self):
        return f"<Post {self.id} ({self.status})>"
