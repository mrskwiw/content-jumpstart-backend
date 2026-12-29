"""
Pydantic schemas for Client API.
"""

from datetime import datetime
from typing import Literal, Optional, List

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    AliasChoices,
    field_serializer,
    field_validator,
    model_validator,
)
from backend.schemas.enums import Platform


class ClientBase(BaseModel):
    """Base client schema with camelCase/snake_case bidirectional support"""

    @field_validator("email", mode="before")
    @classmethod
    def _coerce_empty_email(cls, v: object) -> object:
        # Frontend sends "" when the field is cleared; treat as absent
        if v == "":
            return None
        return v

    name: str = Field(
        ...,
        validation_alias=AliasChoices("name", "companyName"),
        max_length=255,  # matches clients.name VARCHAR(255) (scripts/schema.sql)
        description="Client company name",
    )
    email: Optional[EmailStr] = Field(
        default=None,
        validation_alias=AliasChoices("email"),
    )
    business_description: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("business_description", "businessDescription"),
    )
    ideal_customer: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("ideal_customer", "idealCustomer", "targetAudience"),
    )
    main_problem_solved: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("main_problem_solved", "mainProblemSolved"),
    )
    tone_preference: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("tone_preference", "tonePreference"),
    )
    platforms: Optional[List[Platform]] = Field(
        default=None,
        validation_alias=AliasChoices("platforms"),
    )
    customer_pain_points: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("customer_pain_points", "customerPainPoints"),
    )
    customer_questions: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("customer_questions", "customerQuestions"),
    )
    industry: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("industry"),
    )
    keywords: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("keywords"),
    )
    competitors: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("competitors"),
    )
    location: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("location"),
    )
    founder_name: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("founder_name", "founderName"),
    )
    brand_personality: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("brand_personality", "brandPersonality"),
    )
    tone_to_avoid: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("tone_to_avoid", "toneToAvoid"),
    )
    data_usage: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("data_usage", "dataUsage"),
    )
    stories: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("stories"),
    )
    misconceptions: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("misconceptions"),
    )
    measurable_results: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("measurable_results", "measurableResults"),
    )
    posting_frequency: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("posting_frequency", "postingFrequency"),
    )
    main_cta: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("main_cta", "mainCta"),
    )
    key_phrases: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("key_phrases", "keyPhrases"),
    )
    recommended_platforms: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("recommended_platforms", "recommendedPlatforms"),
    )

    model_config = ConfigDict(
        populate_by_name=True,  # Accept both snake_case and camelCase
    )


class ClientCreate(ClientBase):
    """
    Schema for creating a client.

    TR-022: Mass assignment protection
    - Only allows: name, email, business_description, ideal_customer, main_problem_solved,
                   tone_preference, platforms, customer_pain_points, customer_questions
    - Protected fields set by system: id, user_id, created_at
    """

    model_config = ConfigDict(extra="forbid")  # TR-022: Reject unknown fields


class ClientUpdate(BaseModel):
    """
    Schema for updating a client (all fields optional).

    TR-022: Mass assignment protection
    - Only allows: name, email, business_description, ideal_customer, main_problem_solved,
                   tone_preference, platforms, customer_pain_points, customer_questions
    - Protected fields (never updatable): id, user_id, created_at
    """

    @field_validator("email", mode="before")
    @classmethod
    def _coerce_empty_email(cls, v: object) -> object:
        if v == "":
            return None
        return v

    name: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("name", "companyName"),
        max_length=255,  # matches clients.name VARCHAR(255) (scripts/schema.sql)
    )
    email: Optional[EmailStr] = Field(
        default=None,
        validation_alias=AliasChoices("email"),
    )
    business_description: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("business_description", "businessDescription"),
    )
    ideal_customer: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("ideal_customer", "idealCustomer", "targetAudience"),
    )
    main_problem_solved: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("main_problem_solved", "mainProblemSolved"),
    )
    tone_preference: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("tone_preference", "tonePreference"),
    )
    platforms: Optional[List[Platform]] = Field(
        default=None,
        validation_alias=AliasChoices("platforms"),
    )
    customer_pain_points: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("customer_pain_points", "customerPainPoints"),
    )
    customer_questions: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("customer_questions", "customerQuestions"),
    )
    industry: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("industry"),
    )
    keywords: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("keywords"),
    )
    competitors: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("competitors"),
    )
    location: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("location"),
    )
    founder_name: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("founder_name", "founderName"),
    )
    brand_personality: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("brand_personality", "brandPersonality"),
    )
    tone_to_avoid: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("tone_to_avoid", "toneToAvoid"),
    )
    data_usage: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("data_usage", "dataUsage"),
    )
    stories: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("stories"),
    )
    misconceptions: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("misconceptions"),
    )
    measurable_results: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("measurable_results", "measurableResults"),
    )
    posting_frequency: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("posting_frequency", "postingFrequency"),
    )
    main_cta: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("main_cta", "mainCta"),
    )
    key_phrases: Optional[List[str]] = Field(
        default=None,
        validation_alias=AliasChoices("key_phrases", "keyPhrases"),
    )
    # BUGS #337: the client page's "Custom Notes"; "" clears them.
    notes: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("notes"),
        max_length=10_000,
    )

    model_config = ConfigDict(
        populate_by_name=True,  # Accept both snake_case and camelCase
        extra="forbid",  # TR-022: Reject unknown fields like user_id
    )


class GoogleListingResponse(BaseModel):
    """The client's operator-confirmed Google Maps listing (BUGS #359)."""

    status: Literal["confirmed", "no_listing"]
    place_id: Optional[str] = Field(default=None, serialization_alias="placeId")
    name: Optional[str] = None
    address: Optional[str] = None
    confirmed_at: Optional[datetime] = Field(default=None, serialization_alias="confirmedAt")

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("confirmed_at")
    def serialize_confirmed_at(self, value: Optional[datetime], _info: object) -> Optional[str]:
        """Serialize with an explicit UTC offset, like the other client timestamps."""
        if value is None:
            return None
        from datetime import timezone

        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()


class GoogleListingUpdate(BaseModel):
    """Body of PUT /api/clients/{id}/google-listing (BUGS #359).

    ``confirmed`` saves the listing the operator picked; ``no_listing`` records that
    the business has no Google listing, so reports stop asking.
    """

    status: Literal["confirmed", "no_listing"]
    place_id: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("place_id", "placeId"),
    )
    name: Optional[str] = Field(default=None, max_length=255)
    address: Optional[str] = Field(default=None, max_length=500)
    # The business name and location the operator searched with (the candidates
    # response's queryName/queryLocation). The save is refused (409) if the client's
    # profile no longer names that business, e.g. it moved while the picker was open.
    for_name: str = Field(
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("for_name", "forName"),
    )
    for_location: str = Field(
        min_length=1,
        max_length=500,
        validation_alias=AliasChoices("for_location", "forLocation"),
    )

    model_config = ConfigDict(extra="forbid", populate_by_name=True, str_strip_whitespace=True)

    @model_validator(mode="after")
    def _place_id_matches_status(self) -> "GoogleListingUpdate":
        if self.status == "confirmed" and not self.place_id:
            raise ValueError("placeId is required when status is 'confirmed'")
        if self.status == "no_listing" and (self.place_id or self.name or self.address):
            raise ValueError("A 'no_listing' answer carries no listing details")
        return self


class GoogleListingCandidate(BaseModel):
    """One Google Maps listing an operator can confirm as the client's (BUGS #359)."""

    place_id: str = Field(serialization_alias="placeId")
    name: str
    address: Optional[str] = None
    website: Optional[str] = None
    rating: Optional[float] = None
    reviews_count: Optional[int] = Field(default=None, serialization_alias="reviewsCount")
    category: Optional[str] = None
    suggested: bool = False

    model_config = ConfigDict(populate_by_name=True)


class GoogleListingCandidatesResponse(BaseModel):
    """Result of GET /api/clients/{id}/google-listing/candidates (BUGS #359)."""

    query_name: str = Field(serialization_alias="queryName")
    query_location: str = Field(serialization_alias="queryLocation")
    candidates: List[GoogleListingCandidate]

    model_config = ConfigDict(populate_by_name=True)


class ClientResponse(BaseModel):
    """
    Schema for client response.

    TR-022: Includes all fields including read-only ones
    """

    id: str
    name: str = Field(..., serialization_alias="companyName")
    email: Optional[EmailStr] = None
    business_description: Optional[str] = Field(
        default=None, serialization_alias="businessDescription"
    )
    ideal_customer: Optional[str] = Field(default=None, serialization_alias="idealCustomer")
    main_problem_solved: Optional[str] = Field(
        default=None, serialization_alias="mainProblemSolved"
    )
    tone_preference: Optional[str] = Field(default=None, serialization_alias="tonePreference")
    platforms: Optional[List[Platform]] = None
    customer_pain_points: Optional[List[str]] = Field(
        default=None, serialization_alias="customerPainPoints"
    )
    customer_questions: Optional[List[str]] = Field(
        default=None, serialization_alias="customerQuestions"
    )
    industry: Optional[str] = None
    keywords: Optional[List[str]] = None
    competitors: Optional[List[str]] = None
    location: Optional[str] = None
    founder_name: Optional[str] = Field(default=None, serialization_alias="founderName")
    brand_personality: Optional[List[str]] = Field(
        default=None, serialization_alias="brandPersonality"
    )
    tone_to_avoid: Optional[str] = Field(default=None, serialization_alias="toneToAvoid")
    data_usage: Optional[str] = Field(default=None, serialization_alias="dataUsage")
    stories: Optional[List[str]] = None
    misconceptions: Optional[List[str]] = None
    measurable_results: Optional[str] = Field(default=None, serialization_alias="measurableResults")
    posting_frequency: Optional[str] = Field(default=None, serialization_alias="postingFrequency")
    main_cta: Optional[str] = Field(default=None, serialization_alias="mainCta")
    key_phrases: Optional[List[str]] = Field(default=None, serialization_alias="keyPhrases")
    recommended_platforms: Optional[List[str]] = Field(
        default=None, serialization_alias="recommendedPlatforms"
    )
    notes: Optional[str] = None  # BUGS #337
    google_listing: Optional[GoogleListingResponse] = Field(
        default=None, serialization_alias="googleListing"
    )  # BUGS #359
    created_at: datetime = Field(..., serialization_alias="createdAt")

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,  # Allow both snake_case and camelCase
    )

    @field_serializer("created_at")
    def serialize_datetime(self, value, _info):
        """Serialize datetime with UTC timezone."""
        if value is None:
            return None
        from datetime import timezone

        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()


class ClientRestoreResponse(ClientResponse):
    """A restored client plus what happened to the scheduled posts its archive cancelled.

    BUGS #343: posts whose time is still ahead are re-queued; past-due ones stay
    cancelled, and the UI says how many.
    """

    scheduled_posts_requeued: int = Field(default=0, serialization_alias="scheduledPostsRequeued")
    scheduled_posts_not_requeued: int = Field(
        default=0, serialization_alias="scheduledPostsNotRequeued"
    )
