"""Pydantic schemas for the Client Research API."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ClientResearchRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200, description="Business name")
    location: str = Field(..., min_length=1, max_length=200, description="City, state or region")
    website: Optional[str] = Field(
        None, max_length=500, description="Optional — adds a site-specific search"
    )
    client_id: Optional[str] = Field(
        None,
        max_length=100,
        description="Optional — an existing client of yours; the result is then saved to its Research Results",
    )


class ClientResearchResponse(BaseModel):
    brief: Dict[str, Any]  # snake_case ClientBrief fields
    confidence: Dict[str, float]  # field_name → 0.0–1.0
    sources: List[str]  # unique URLs used
    duration_seconds: float
    stub_mode: bool = False
    warning: Optional[str] = None
    credit_cost: int = 200


class ClientResearchAttachRequest(BaseModel):
    """A paid client-research result to save against a client created after the research."""

    brief: Dict[str, Any]
    confidence: Dict[str, float] = Field(default_factory=dict)
    sources: List[str] = Field(default_factory=list)
    duration_seconds: Optional[float] = None


class ClientResearchSavedResponse(BaseModel):
    """The research result row that holds the saved client research."""

    id: str
