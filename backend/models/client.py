"""
Client model.
"""

import re
from typing import Any, Dict, Optional

from sqlalchemy import Column, DateTime, ForeignKey, String, Text, JSON
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from backend.database import Base
from backend.models.mixins import SoftDeleteMixin


# BUGS #359: the six columns that hold a client's confirmed Google listing.
GOOGLE_LISTING_COLUMNS = (
    "google_listing_status",
    "google_place_id",
    "google_listing_name",
    "google_listing_address",
    "google_listing_confirmed_at",
    "google_listing_confirmed_by",
    "google_listing_subject",
)


def same_subject(a: Optional[str], b: Optional[str]) -> bool:
    """Whether two business names (or two locations) name the same thing (BUGS #359).

    Case, punctuation and spacing are ignored: "Austin, TX" equals "austin tx".
    A confirmed Google listing belongs to the profile name and location it was
    confirmed for; any other difference means another business or branch.

    Args:
        a: One name or location.
        b: The other.

    Returns:
        True when both reduce to the same words.
    """

    def words(value: Optional[str]) -> str:
        return " ".join(re.findall(r"\w+", (value or "").casefold()))

    return words(a) == words(b)


def subject_key(name: Optional[str], location: Optional[str]) -> str:
    """The business a Google listing was confirmed for, as stored (BUGS #359).

    Name and location reduced as ``same_subject`` reduces them, so two subjects
    match exactly when their keys are equal.

    Args:
        name: Business name.
        location: Business location.

    Returns:
        "<name words>|<location words>", lowercase.
    """

    def words(value: Optional[str]) -> str:
        return " ".join(re.findall(r"\w+", (value or "").casefold()))

    return f"{words(name)}|{words(location)}"


class Client(Base, SoftDeleteMixin):
    """Client company"""

    __tablename__ = "clients"
    __table_args__ = {"extend_existing": True}

    id = Column(String, primary_key=True)
    user_id = Column(
        String, ForeignKey("users.id"), nullable=False, index=True
    )  # TR-021: creator (created_by); COLLAB-01: access is by team_id, not this
    team_id = Column(
        String, ForeignKey("teams.id"), nullable=True, index=True
    )  # COLLAB-01: owning team (the access axis); backfilled for legacy rows
    name = Column(String, nullable=False, index=True)
    email = Column(String)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # ClientBrief fields (from wizard)
    business_description = Column(Text, nullable=True)
    ideal_customer = Column(Text, nullable=True)
    main_problem_solved = Column(Text, nullable=True)
    tone_preference = Column(String, nullable=True, default="professional")
    platforms = Column(JSON, nullable=True)
    customer_pain_points = Column(JSON, nullable=True)
    customer_questions = Column(JSON, nullable=True)
    industry = Column(
        String, nullable=True
    )  # Specific industry/niche (e.g., "dental practice", "project management software") for competitive analysis
    keywords = Column(
        JSON, nullable=True
    )  # SEO keywords for content optimization (array of strings). If 5+ keywords provided, can skip SEO research tool.
    competitors = Column(
        JSON, nullable=True
    )  # List of competitor names (1-5) for competitive analysis. Auto-populates competitive analysis tool.
    location = Column(
        String, nullable=True
    )  # Geographic location/region (e.g., "San Francisco", "USA", "Global") for market context

    # Extended profile fields (from pre-call interview)
    founder_name = Column(String, nullable=True)  # Founder/owner name for personal brand content
    brand_personality = Column(
        JSON, nullable=True
    )  # Personality traits (e.g., ["direct", "witty"])
    tone_to_avoid = Column(Text, nullable=True)  # Tone/style the client does NOT want
    data_usage = Column(String, nullable=True, default="moderate")  # heavy / moderate / minimal
    stories = Column(JSON, nullable=True)  # Founder journey, customer wins, anecdotes
    misconceptions = Column(JSON, nullable=True)  # Industry myths / topics to avoid
    measurable_results = Column(
        Text, nullable=True
    )  # Stats and proof points (e.g., "90% success rate")
    posting_frequency = Column(
        String, nullable=True
    )  # Desired posting cadence (e.g., "3-4x weekly")
    main_cta = Column(String, nullable=True)  # Primary call-to-action text
    key_phrases = Column(JSON, nullable=True)  # Key brand/product phrases extracted from brief
    recommended_platforms = Column(
        JSON, nullable=True
    )  # Platform recommendations from platform_strategy research tool (e.g., ["linkedin", "twitter", "blog"])
    notes = Column(Text, nullable=True)  # BUGS #337: the operator's free-text "Custom Notes"
    # BUGS #359: the client's own Google Maps listing, confirmed by an operator. The
    # Business Report reads reviews only from this listing; it never picks one itself.
    # status: "confirmed" (place id set) or "no_listing" (the business has none).
    google_place_id = Column(String(255), nullable=True)
    google_listing_name = Column(String(255), nullable=True)
    google_listing_address = Column(String(500), nullable=True)
    google_listing_status = Column(String(20), nullable=True)
    google_listing_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    google_listing_confirmed_by = Column(Text, nullable=True)  # user id
    # subject_key(name, location) of the profile the choice was made for. A report on
    # any other name or location uses no reviews, whatever order edits land in.
    google_listing_subject = Column(Text, nullable=True)

    @property
    def google_listing(self) -> Optional[Dict[str, Any]]:
        """The confirmed Google listing as the API returns it, or None (BUGS #359).

        None unless the choice was made for the profile's current name and location:
        that is when a Business Report uses it, so the dashboard never shows a
        listing as confirmed when reports would skip it.
        """
        if self.google_listing_status not in ("confirmed", "no_listing"):
            return None
        if self.google_listing_subject != subject_key(self.name, self.location):
            return None
        return {
            "status": self.google_listing_status,
            "place_id": self.google_place_id,
            "name": self.google_listing_name,
            "address": self.google_listing_address,
            "confirmed_at": self.google_listing_confirmed_at,
        }

    # Relationships (using fully qualified paths to avoid conflicts with Pydantic models in src.models)
    user = relationship("backend.models.user.User", foreign_keys=[user_id])  # TR-021: Client owner
    projects = relationship(
        "backend.models.project.Project",
        back_populates="client",
        cascade="all, delete-orphan",
    )
    deliverables = relationship("backend.models.deliverable.Deliverable", back_populates="client")
    communications = relationship(
        "Communication", back_populates="client", cascade="all, delete-orphan"
    )
    keywords_list = relationship(
        "backend.models.client_keywords.ClientKeyword",
        back_populates="client",
        cascade="all, delete-orphan",
        foreign_keys="[backend.models.client_keywords.ClientKeyword.client_id]",
    )

    def __repr__(self):
        return f"<Client {self.name}>"
