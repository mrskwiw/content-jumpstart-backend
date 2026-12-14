"""
Cost API Response Schemas

Pydantic schemas for token usage and cost reporting endpoints.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

# Every cost response is read by the frontend in camelCase (src/api/costs.ts).
# Aliasing only some fields by hand left the rest snake_case on the wire, so the
# frontend read undefined and Project Detail crashed (BUGS #253). Generate the
# alias for every field instead; populate_by_name keeps snake_case construction.
_CAMEL_CONFIG = ConfigDict(from_attributes=True, populate_by_name=True, alias_generator=to_camel)


class ProjectCostSummary(BaseModel):
    """Cost summary for a single project"""

    project_id: str = Field(..., serialization_alias="projectId")
    project_name: str = Field(..., serialization_alias="projectName")
    total_runs: int = Field(..., serialization_alias="totalRuns")
    total_posts: int = Field(..., serialization_alias="totalPosts")
    total_input_tokens: int = Field(..., serialization_alias="totalInputTokens")
    total_output_tokens: int = Field(..., serialization_alias="totalOutputTokens")
    total_cache_creation_tokens: int
    total_cache_read_tokens: int
    total_generation_cost_usd: float
    total_research_tools: int
    total_research_cost_usd: float
    total_cost_usd: float
    cost_per_post: Optional[float] = None

    model_config = _CAMEL_CONFIG


class RunCostBreakdown(BaseModel):
    """Detailed cost breakdown for a single run"""

    run_id: str = Field(..., serialization_alias="runId")
    project_id: str = Field(..., serialization_alias="projectId")
    status: str
    started_at: datetime
    completed_at: Optional[datetime] = None
    total_input_tokens: int = Field(..., serialization_alias="totalInputTokens")
    total_output_tokens: int = Field(..., serialization_alias="totalOutputTokens")
    total_cache_creation_tokens: int
    total_cache_read_tokens: int
    total_cost_usd: float
    estimated_cost_usd: Optional[float] = None
    total_posts: int = Field(..., serialization_alias="totalPosts")
    posts_with_token_data: int
    avg_cost_per_post: Optional[float] = None
    cache_savings_usd: Optional[float] = Field(
        None, description="Estimated cost savings from prompt caching"
    )

    model_config = _CAMEL_CONFIG


class CostTrend(BaseModel):
    """Daily cost data point for trends"""

    date: str  # ISO date string (YYYY-MM-DD)
    cost_usd: float

    model_config = _CAMEL_CONFIG


class UserCostSummary(BaseModel):
    """Cost summary across all user's projects"""

    user_id: str = Field(..., serialization_alias="userId")
    period_days: int = Field(description="Number of days analyzed")
    total_projects: int
    total_runs: int = Field(..., serialization_alias="totalRuns")
    total_input_tokens: int = Field(..., serialization_alias="totalInputTokens")
    total_output_tokens: int = Field(..., serialization_alias="totalOutputTokens")
    total_generation_cost_usd: float
    total_research_tools: int
    total_research_cost_usd: float
    total_cost_usd: float
    top_projects: List[Dict[str, Any]] = Field(
        description="Top 5 most expensive projects",
        default_factory=list,
    )
    cost_trend: List[CostTrend] = Field(
        description="Daily cost trend (last 7 days)",
        default_factory=list,
    )

    model_config = _CAMEL_CONFIG


class ResearchCostSummary(BaseModel):
    """Research tool cost summary for a client"""

    client_id: str = Field(..., serialization_alias="clientId")
    client_name: str = Field(..., serialization_alias="clientName")
    total_research_tools: int = Field(description="Total number of research tools executed")
    # Business pricing was withdrawn as outdated (Bug #51) and is no longer tracked per
    # result, so these two are null. They used to be required with nothing supplying
    # them, which made every call to this endpoint a 500.
    total_business_price_usd: Optional[float] = Field(
        None, description="Total business model price; null while pricing is untracked (Bug #51)"
    )
    total_actual_cost_usd: float = Field(description="Total actual API cost")
    price_difference_usd: Optional[float] = Field(
        None, description="Business price - actual cost; null while pricing is untracked (Bug #51)"
    )
    tools_breakdown: List[Dict[str, Any]] = Field(
        description="Per-tool cost breakdown",
        default_factory=list,
    )

    model_config = _CAMEL_CONFIG
