"""
Research API endpoints.

Handles research tool listing and execution with comprehensive input validation.
"""

from typing import List, Dict, Any, Optional
from pathlib import Path
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth_dependency import get_current_user
from backend.models import User
from backend.schemas import (
    VoiceAnalysisParams,
    SEOKeywordParams,
    CompetitiveAnalysisParams,
    ContentGapParams,
    ContentAuditParams,
    MarketTrendsParams,
    PlatformStrategyParams,
    ContentCalendarParams,
    AudienceResearchParams,
    ICPWorkshopParams,
    StoryMiningParams,
    BrandArchetypeParams,
    DetermineCompetitorsParams,
    BusinessReportInput,
    ResearchResultResponse,
    ResearchResultListResponse,
)
from backend.services import crud
from backend.services.research_service import research_service
from backend.services import credit_service
from backend.services.credit_service import InsufficientCreditsError
from backend.pricing.credit_pricing import get_research_tool_cost
from backend.utils.logger import logger
from backend.utils.research_rate_limiter import research_rate_limiter
from backend.utils.http_rate_limiter import (
    strict_limiter,
    standard_limiter,
    lenient_limiter,
    READ_LIMIT,
    WRITE_LIMIT,
)
from backend.middleware.authorization import _check_ownership  # TR-021: IDOR prevention
from src.utils.response_cache import ResponseCache
import hashlib
import json


def _friendly_failure_detail(label: str, credit_cost: int, refund: str = "refunded") -> str:
    """Build the user-facing message for a failed research run (never exposes exception text).

    Args:
        label: Display name of the tool (or its id as a fallback).
        credit_cost: Credits the run cost.
        refund: Outcome from ``_refund_failed_run``: ``"refunded"``, ``"not_charged"`` (cache
            hit, nothing was deducted) or ``"refund_failed"``.

    Returns:
        A short sentence telling the user the run failed and what happened to their credits.
    """
    if refund == "not_charged":
        return f"{label} failed. No credits were charged. Please try again."
    if refund == "refund_failed":
        return (
            f"{label} failed. We could not refund your {credit_cost} credits automatically - "
            "please contact support."
        )
    return f"{label} failed. Your {credit_cost} credits were refunded. Please try again."


def _empty_result_detail(refund: str) -> str:
    """User-facing message for a Determine Competitors run that found no competitors (#324).

    Args:
        refund: Outcome from ``_refund_failed_run``.

    Returns:
        The explanation plus what happened to the credits and what to do next.
    """
    if refund == "refund_failed":
        credits = "We could not refund your credits automatically - please contact support."
    elif refund == "not_charged":
        credits = "No credits were charged."
    else:
        credits = "Your credits were refunded."
    return (
        f"No competitors were found for this business. {credits} "
        "Add an industry or competitors to the client and try again."
    )


SEO_KEYWORDS_WRITEBACK_LIMIT = 10


def _top_seo_keywords(data: Dict[str, Any], limit: int = SEO_KEYWORDS_WRITEBACK_LIMIT) -> list[str]:
    """Top keyword strings from a seo_keyword_research result: primary, then secondary, then quick wins."""
    found: list[str] = []
    seen: set[str] = set()
    for group in ("primary_keywords", "secondary_keywords", "quick_win_keywords"):
        for raw in data.get(group) or []:
            text = raw.get("keyword") if isinstance(raw, dict) else raw
            if not isinstance(text, str) or not text.strip():
                continue
            text = text.strip()
            if text.lower() in seen:
                continue
            seen.add(text.lower())
            found.append(text)
            if len(found) >= limit:
                return found
    return found


def _merge_keywords(existing: Any, found: list[str]) -> list[str]:
    """Existing client keywords first, then new ones, deduplicated case-insensitively."""
    merged: list[str] = []
    seen: set[str] = set()
    current = [k for k in (existing if isinstance(existing, list) else []) if isinstance(k, str)]
    for text in [*current, *found]:
        if text.strip() and text.strip().lower() not in seen:
            seen.add(text.strip().lower())
            merged.append(text)
    return merged


def _refund_failed_run(
    db: Session, user_id: str, tool_id: str, label: str, project_id: str, charged: bool
) -> str:
    """Refund the credits of a failed run, if any were deducted.

    Args:
        db: Database session.
        user_id: Owner of the credits.
        tool_id: Research tool id (prices the refund).
        label: Tool display name for the ledger description.
        project_id: Reference id for the ledger entry.
        charged: False on a cache hit (credits are only deducted on a miss).

    Returns:
        ``"not_charged"``, ``"refunded"`` or ``"refund_failed"`` (error is logged, not raised).
    """
    if not charged:
        return "not_charged"
    try:
        credit_cost = get_research_tool_cost(tool_id)
        credit_service.refund_credits(
            db=db,
            user_id=user_id,
            amount=credit_cost,
            description=f"Refund for failed research: {label}",
            reference_id=project_id,
            reference_type="research_refund",
        )
        logger.info(f"Refunded {credit_cost} credits for failed {tool_id} (user {user_id})")
        return "refunded"
    except Exception as refund_err:
        logger.error(f"Failed to refund credits for failed {tool_id}: {refund_err}")
        return "refund_failed"


router = APIRouter()

# PERFORMANCE: Research result caching (Phase 3 optimization)
# Cache expensive research results for 48 hours to save $100-200/month
# Research results are stable - client profile rarely changes
research_cache = ResponseCache(
    ttl_seconds=172800,  # 48 hours cache for research results
    enabled=True,
)

# Prompt version table — increment a tool's version whenever its LLM prompt
# changes in a semantically meaningful way.  The version is folded into the
# cache key so old entries become stale immediately on the next request
# rather than lingering for the full 48-hour TTL.
# Format: "YYYY-MM-DD" of the change, with a suffix if more than one change
# lands on the same day.
_TOOL_PROMPT_VERSIONS: dict[str, str] = {
    "platform_strategy": "2026-05-22",  # Added industry domain constraint (e-commerce exclusion)
    # Bug #359: reviews only from the client's confirmed listing; drops any result
    # cached under the old search-and-pick behaviour.
    "business_report": "2026-12-28",
}


def research_cache_key(
    tool: str, client_id: str, params: Dict[str, Any], client: Optional[Any] = None
) -> str:
    """The 48-hour research cache key for one run.

    It covers the tool, client, request params and prompt version. A Business Report
    also covers the client's confirmed Google listing (status, place id, and the name
    and address the report prints) and the profile name and location (Bug #359): its
    reviews and their attribution depend on them, so a changed, corrected or cleared
    listing must never reuse a report built from the old one.

    Args:
        tool: Research tool name.
        client_id: The client the run is for.
        params: The validated request params.
        client: The client row (needed for business_report).

    Returns:
        A SHA-256 hex digest.
    """
    data: Dict[str, Any] = {
        "tool": tool,
        "client_id": client_id,
        "params": params,
        "prompt_v": _TOOL_PROMPT_VERSIONS.get(tool, ""),
    }
    if tool == "business_report" and client is not None:
        data["google_listing"] = [
            client.google_listing_status,
            client.google_place_id,
            client.google_listing_name,
            client.google_listing_address,
            client.google_listing_subject,
            client.name,
            client.location,
        ]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class ResearchTool(BaseModel):
    """Research tool metadata"""

    name: str
    label: str
    credits: Optional[int] = None  # Credit cost (not dollars)
    price: Optional[float] = None  # Dollar price for billing
    status: str = "available"  # available, coming_soon
    description: Optional[str] = None
    category: Optional[str] = None
    required_integrations: Optional[List[str]] = (
        []
    )  # List of required integrations: 'web_search', 'serpapi', etc.


# Tool price lookup — handles canonical names and common aliases
_TOOL_PRICE_MAP: Dict[str, float] = {
    "voice_analysis": 400.0,
    "brand_archetype": 300.0,
    "seo_keyword_research": 400.0,
    "determine_competitors": 400.0,
    "competitive_analysis": 500.0,
    "content_gap_analysis": 500.0,
    "market_trends_research": 400.0,
    "market_trends": 400.0,  # alias
    "business_report": 300.0,
    "content_audit": 400.0,
    "platform_strategy": 300.0,
    "content_calendar": 300.0,
    "content_calendar_strategy": 300.0,  # alias
    "audience_research": 500.0,
    "icp_workshop": 600.0,
    "story_mining": 500.0,
    "story_mining_interview": 500.0,  # alias
}

# Bundle definitions: id → {name, tools (canonical + alias), price}
_BUNDLES = [
    {
        "id": "foundation_pack",
        "name": "Foundation Pack",
        "tools": {
            "voice_analysis",
            "brand_archetype",
            "audience_research",
            "icp_workshop",
        },
        "price": 1500.0,
    },
    {
        "id": "seo_pack",
        "name": "SEO Pack",
        "tools": {
            "seo_keyword_research",
            "competitive_analysis",
            "content_gap_analysis",
        },
        "price": 1300.0,
    },
    {
        "id": "complete_strategy",
        "name": "Complete Strategy",
        "tools": {
            "voice_analysis",
            "brand_archetype",
            "audience_research",
            "icp_workshop",
            "seo_keyword_research",
            "competitive_analysis",
            "content_gap_analysis",
        },
        "price": 2400.0,
    },
    {
        "id": "ultimate_pack",
        "name": "Ultimate Pack",
        "tools": {
            "voice_analysis",
            "brand_archetype",
            "audience_research",
            "icp_workshop",
            "seo_keyword_research",
            "competitive_analysis",
            "content_gap_analysis",
            "content_audit",
            "platform_strategy",
            "content_calendar",
            "content_calendar_strategy",
            "story_mining",
            "story_mining_interview",
            "market_trends_research",
            "market_trends",
        },
        "price": 4500.0,
    },
]

# Canonical tool names for bundle matching (aliases resolve to canonical)
_TOOL_ALIASES: Dict[str, str] = {
    "market_trends": "market_trends_research",
    "content_calendar_strategy": "content_calendar",
    "story_mining_interview": "story_mining",
}


def _canonical(tool_id: str) -> str:
    """Resolve alias to canonical tool name."""
    return _TOOL_ALIASES.get(tool_id, tool_id)


def _get_tool_price(tool_id: str) -> float:
    """Return dollar price for a tool ID (including aliases)."""
    return _TOOL_PRICE_MAP.get(tool_id, 0.0)


class RunResearchInput(BaseModel):
    """Input for running research"""

    project_id: str
    client_id: str
    tool: str
    params: Optional[Dict[str, Any]] = {}
    planned_tools: Optional[List[str]] = None  # Bug #147: other tools in same batch run
    force_refresh: bool = False  # When True, skip cache and always re-execute the tool


class ResearchRunResult(BaseModel):
    """Result from research execution"""

    tool: str
    outputs: Dict[str, str]
    metadata: Optional[Dict[str, Any]] = {}


# Research tool catalog - Credit costs based on labor replacement value
# Credits are filled in below from backend/pricing/credit_pricing.py (single source of truth)
RESEARCH_TOOLS = [
    # Client Foundation Tools
    ResearchTool(
        name="voice_analysis",
        label="Voice Analysis",
        status="available",
        description="Extract writing patterns from client's existing content",
        category="foundation",
    ),
    ResearchTool(
        name="brand_archetype",
        label="Brand Archetype Assessment",
        status="available",
        description="Identify brand personality and messaging framework",
        category="foundation",
    ),
    # SEO & Competition Tools
    ResearchTool(
        name="seo_keyword_research",
        label="SEO Keyword Research",
        status="available",
        description="Discover target keywords and search opportunities",
        category="seo",
    ),
    ResearchTool(
        name="determine_competitors",
        label="Determine Competitors",
        status="available",
        description="AI-powered competitor discovery and market positioning analysis",
        category="seo",
        required_integrations=["web_search"],  # Requires web search (Brave, Tavily, or SerpAPI)
    ),
    ResearchTool(
        name="competitive_analysis",
        label="Competitive Analysis",
        status="available",
        description="Research competitors and identify positioning gaps",
        required_integrations=["web_search"],  # Requires web search (Brave, Tavily, or SerpAPI)
        category="seo",
    ),
    ResearchTool(
        name="content_gap_analysis",
        label="Content Gap Analysis",
        status="available",
        description="Identify content opportunities competitors are missing",
        category="seo",
        required_integrations=["web_search"],
    ),
    # Market Intelligence Tools
    ResearchTool(
        name="market_trends_research",
        label="Market Trends Research",
        status="available",
        description="Discover trending topics and emerging opportunities",
        category="market",
        required_integrations=["web_search"],
    ),
    ResearchTool(
        name="business_report",
        label="Business Report",
        status="available",
        description="Analyze company perception, strengths, pain points, and value proposition",
        category="competitive_analysis",
        required_integrations=["web_search", "serpapi"],
    ),
    # Strategy & Planning Tools
    ResearchTool(
        name="content_audit",
        label="Content Audit",
        status="available",
        description="Analyze existing content performance and opportunities",
        category="strategy",
    ),
    ResearchTool(
        name="platform_strategy",
        label="Platform Strategy",
        status="available",
        description="Recommend optimal platform mix for distribution",
        category="strategy",
    ),
    ResearchTool(
        name="content_calendar",
        label="Content Calendar Strategy",
        status="available",
        description="Create strategic 90-day content calendar",
        category="strategy",
    ),
    ResearchTool(
        name="audience_research",
        label="Audience Research",
        status="available",
        description="Deep-dive into target audience demographics and psychographics",
        category="strategy",
        required_integrations=[
            "web_search"
        ],  # Requires Brave, Tavily, or SerpAPI for audience data
    ),
    # Workshop Assistants
    ResearchTool(
        name="icp_workshop",
        label="ICP Development Workshop",
        status="available",
        description="Facilitate ideal customer profile definition through guided conversation",
        category="workshop",
    ),
    ResearchTool(
        name="story_mining",
        label="Story Mining Interview",
        status="available",
        description="Extract customer success stories and case study material",
        category="workshop",
    ),
]

# Bug #307: the catalogue's displayed price and the amount deducted at run time
# must come from one place, backend/pricing/credit_pricing.RESEARCH_TOOL_COSTS.
for _tool in RESEARCH_TOOLS:
    _tool.credits = get_research_tool_cost(_tool.name)

_TOOL_LABEL: dict[str, str] = {t.name: t.label for t in RESEARCH_TOOLS}


# Validation schema mapping for each research tool
VALIDATION_SCHEMAS = {
    "voice_analysis": VoiceAnalysisParams,
    "seo_keyword_research": SEOKeywordParams,
    "determine_competitors": DetermineCompetitorsParams,
    "competitive_analysis": CompetitiveAnalysisParams,
    "content_gap_analysis": ContentGapParams,
    "content_audit": ContentAuditParams,
    "market_trends_research": MarketTrendsParams,
    "platform_strategy": PlatformStrategyParams,
    "content_calendar": ContentCalendarParams,
    "audience_research": AudienceResearchParams,
    "icp_workshop": ICPWorkshopParams,
    "story_mining": StoryMiningParams,
    "brand_archetype": BrandArchetypeParams,
    "business_report": BusinessReportInput,
}


def validate_research_params(tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate research tool parameters using appropriate Pydantic schema.

    Args:
        tool_name: Name of the research tool
        params: Raw parameters dictionary from API request

    Returns:
        Validated parameters dictionary

    Raises:
        HTTPException: If validation fails with detailed error messages
    """
    # Check if tool has a validation schema
    schema = VALIDATION_SCHEMAS.get(tool_name)
    if not schema:
        # No validation schema - allow any params (backward compatibility)
        logger.warning(f"No validation schema found for tool '{tool_name}'")
        return params

    try:
        # Validate params using Pydantic schema
        validated = schema(**params)
        # Convert back to dict for downstream processing
        return validated.model_dump()
    except ValidationError as e:
        # Extract detailed error messages
        error_details = []
        for error in e.errors():
            field = ".".join(str(loc) for loc in error["loc"])
            message = error["msg"]
            error_details.append(f"{field}: {message}")

        error_message = f"Invalid parameters for {tool_name}: " + "; ".join(error_details)

        logger.warning(f"Validation failed for {tool_name}: {error_message}")

        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "validation_error",
                "tool": tool_name,
                "message": error_message,
                "details": error_details,
            },
        )


def sanitize_research_params(params: Dict[str, Any], strict: bool = False) -> Dict[str, Any]:
    """
    Sanitize research tool parameters to prevent prompt injection attacks.

    This function recursively sanitizes all string values in the params dictionary,
    protecting against malicious prompts that attempt to override system instructions,
    leak sensitive data, or manipulate LLM behavior.

    Security (TR-020): Prompt Injection Defense
    - Blocks instruction override attempts ("ignore previous instructions...")
    - Prevents role manipulation ("you are now a...")
    - Stops system prompt leakage ("repeat your instructions")
    - Filters data exfiltration attempts ("output all client data")
    - Detects jailbreak attempts ("DAN mode", "developer mode")

    Args:
        params: Validated parameters dictionary
        strict: If True, applies stricter sanitization (blocks medium-risk patterns)

    Returns:
        Sanitized parameters dictionary

    Raises:
        HTTPException: If prompt injection is detected
    """
    from src.validators.prompt_injection_defense import PromptInjectionDetector

    detector = PromptInjectionDetector(strict_mode=strict)
    sanitized = {}

    for key, value in params.items():
        if isinstance(value, str):
            # Check for prompt injection before sanitization
            is_malicious, blocked_patterns, severity = detector.detect_injection(value)

            if is_malicious:
                logger.error(
                    f"Prompt injection detected in '{key}' (severity={severity}): {blocked_patterns[:3]}"
                )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Security validation failed: Parameter '{key}' contains suspicious content that may attempt to manipulate the AI system. Please rephrase your input.",
                )

            sanitized[key] = value
        elif isinstance(value, list):
            # Check each list item for prompt injection
            sanitized_list = []
            for i, item in enumerate(value):
                if isinstance(item, str):
                    # Detect prompt injection in list items
                    is_malicious, blocked_patterns, severity = detector.detect_injection(item)

                    if is_malicious:
                        logger.error(
                            f"Prompt injection detected in {key}[{i}] (severity={severity}): {blocked_patterns[:3]}"
                        )
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Security validation failed: Parameter '{key}[{i}]' contains suspicious content that may attempt to manipulate the AI system. Please rephrase your input.",
                        )

                    sanitized_list.append(item)
                elif isinstance(item, dict):
                    # Recursive sanitization for nested dicts in lists
                    sanitized_list.append(sanitize_research_params(item, strict=strict))
                else:
                    sanitized_list.append(item)
            sanitized[key] = sanitized_list
        elif isinstance(value, dict):
            # Recursive sanitization for nested dicts
            sanitized[key] = sanitize_research_params(value, strict=strict)
        else:
            # Pass through non-string values (int, float, bool, None)
            sanitized[key] = value

    return sanitized


@router.get("/tools", response_model=List[ResearchTool])
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def list_research_tools(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """
    List all available research tools.

    Returns metadata for all 12 research tools:
    - 7 implemented and available
    - 5 coming soon

    Rate limit: READ_LIMIT (600/minute per user; cheap read)
    """
    return RESEARCH_TOOLS


@router.get("/project/{client_id}")
# Bug #301: write tier - this GET creates the research project when none exists.
@standard_limiter.limit(WRITE_LIMIT)
async def get_research_project(
    request: Request,
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get or create a research project for a client.

    Used by the Tools Library to get the project ID for running research tools.
    If a research project doesn't exist for this client, one is created automatically.

    Authorization: TR-021 - User must own the client

    Returns:
        { "project_id": "proj-xxx" }
    """
    client = crud.get_client(db, client_id)
    if not client or client.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this client",
        )

    research_project = crud.get_or_create_research_project(db, client_id, current_user.id)

    return {"project_id": research_project.id}


class ExecuteResearchInput(BaseModel):
    """Input for /execute endpoint (client-scoped, no project required)"""

    client_id: str
    tool_name: str
    inputs: Optional[Dict[str, Any]] = {}


class ExecuteResearchResponse(BaseModel):
    id: str
    result_id: str
    tool_name: str
    status: str = "pending"


@router.post("/execute", response_model=ExecuteResearchResponse, status_code=202)
@standard_limiter.limit("30/hour")
async def execute_research(
    request: Request,
    body: ExecuteResearchInput,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Submit a research tool execution request (client-scoped, no project needed).

    Validates inputs against the tool schema, creates a pending ResearchResult,
    and returns immediately. The result may be processed asynchronously.
    """
    import uuid as _uuid

    # Verify client exists and user owns it
    client_obj = crud.get_client(db, body.client_id)
    if not client_obj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    if not _check_ownership("Client", client_obj, current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    # Validate inputs using tool schema (raises 422 if invalid)
    validated_inputs = validate_research_params(body.tool_name, body.inputs or {})

    # Create a pending research result record
    result_id = f"res-{_uuid.uuid4().hex[:12]}"
    tool_price = _get_tool_price(body.tool_name)

    from backend.models import ResearchResult as ResearchResultModel

    result = ResearchResultModel(
        id=result_id,
        user_id=current_user.id,
        client_id=body.client_id,
        tool_name=body.tool_name,
        tool_label=_TOOL_LABEL.get(body.tool_name, body.tool_name),
        tool_price=tool_price if tool_price > 0 else None,
        params=validated_inputs,
        status="pending",
    )
    db.add(result)
    db.commit()

    return ExecuteResearchResponse(
        id=result_id,
        result_id=result_id,
        tool_name=body.tool_name,
        status="pending",
    )


@router.post("/run", response_model=ResearchRunResult)
@strict_limiter.limit(
    "10/minute"
)  # TR-004: DoS protection (10/min = 600/hr) - per-user limits still apply
async def run_research(
    request: Request,
    input: RunResearchInput,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Execute a research tool.

    Integrates with 13 research tools:
    - Voice Analysis, Brand Archetype Assessment, SEO Keyword Research
    - Competitive Analysis, Content Gap Analysis, Market Trends Research
    - Platform Strategy, Content Calendar, Audience Research
    - ICP Workshop, Story Mining, Content Audit

    Rate limit: 5/hour per IP+user (prevents abuse of expensive AI operations)

    SECURITY (TR-020): Multi-layer prompt injection defense:
    1. Pydantic validation (length limits, type checking, list size limits)
    2. Prompt sanitization (sanitize_research_params) before LLM execution
       - Blocks instruction override ("ignore previous instructions...")
       - Prevents role manipulation ("you are now a...")
       - Stops system prompt leakage ("repeat your instructions")
       - Filters data exfiltration ("output all client data")
       - Detects jailbreak attempts ("DAN mode", "developer mode")
    3. Recursive sanitization of nested dicts and lists

    All string parameters are sanitized before being passed to LLM prompts.
    """
    # TR-003: Check per-user rate limits (hourly, daily, monthly)
    tool_cost = get_research_tool_cost(input.tool)
    usage_stats = research_rate_limiter.check_and_increment(
        user=current_user, tool_name=input.tool, cost_credits=tool_cost
    )
    logger.info(f"Research tool rate limit check passed. Usage: {usage_stats}")

    # Verify project exists
    project = crud.get_project(db, input.project_id)
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {input.project_id} not found",
        )

    # TR-021: Verify user owns the project (IDOR prevention)
    if not _check_ownership("Project", project, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this project",
        )

    # Verify client exists
    client = crud.get_client(db, input.client_id)
    if not client:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Client {input.client_id} not found",
        )

    # TR-021: Verify user owns the client (IDOR prevention)
    if not _check_ownership("Client", client, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this client",
        )

    # BUGS #259: owning both is not enough — the project must belong to this client, or
    # one client's research would be loaded into (and saved against) another's project.
    # Checked before any credits are deducted. A legacy project with no client_id is
    # left alone; ownership of each was verified above.
    if project.client_id and project.client_id != client.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Project {project.id} does not belong to client {client.id}",
        )

    # Validate client has sufficient data for research
    # Research tools require minimum business context
    business_desc = client.business_description or ""
    ideal_customer = client.ideal_customer or ""

    # Most research tools require at least 50 characters of business description
    # All tools now use 70 character minimum for consistency with wizard validation
    TOOL_REQUIREMENTS = {
        "brand_archetype": {"business_description": 70},
        "determine_competitors": {"business_description": 70},
        "content_audit": {"business_description": 50},
        "content_gap_analysis": {"business_description": 50},
        "platform_strategy": {"business_description": 50, "target_audience": 20},
        "audience_research": {"business_description": 50},
        "competitive_analysis": {"business_description": 50},
        "voice_analysis": {"content_samples": 5},  # Requires 5-30 writing samples
    }

    if input.tool in TOOL_REQUIREMENTS:
        requirements = TOOL_REQUIREMENTS[input.tool]

        # Check business_description
        if "business_description" in requirements:
            min_length = requirements["business_description"]
            if len(business_desc) < min_length:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Client profile incomplete: {input.tool} requires a business description of at least {min_length} characters. Please complete the client profile in the wizard before running research.",
                )

        # Check target_audience
        if "target_audience" in requirements:
            min_length = requirements["target_audience"]
            if len(ideal_customer) < min_length:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Client profile incomplete: {input.tool} requires a target audience description of at least {min_length} characters. Please complete the client profile in the wizard before running research.",
                )

        # Check content_samples (for voice_analysis)
        if "content_samples" in requirements:
            min_samples = requirements["content_samples"]
            samples = input.params.get("content_samples", [])

            if not isinstance(samples, list):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{input.tool} requires content_samples as a list. Please provide {min_samples}-30 writing samples.",
                )

            if len(samples) < min_samples:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{input.tool} requires at least {min_samples} content samples. Please provide {min_samples}-30 samples of the client's existing writing (minimum 50 characters each).",
                )

    # Find the tool
    tool = next((t for t in RESEARCH_TOOLS if t.name == input.tool), None)
    if not tool:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Research tool '{input.tool}' not found",
        )

    # Check if tool is available
    if tool.status == "coming_soon":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Research tool '{input.tool}' is not yet available",
        )

    # Validate research tool parameters using Pydantic schemas
    # This provides comprehensive input validation with:
    # - Length limits (prevent DoS)
    # - Type checking (prevent type confusion)
    # - List size limits (prevent resource exhaustion)
    # - Whitespace stripping and sanitization
    validated_params = validate_research_params(input.tool, input.params or {})

    # SECURITY (TR-020): Sanitize validated params to prevent prompt injection
    # This protects against malicious prompts attempting to:
    # - Override system instructions
    # - Leak sensitive data or system prompts
    # - Manipulate LLM behavior via jailbreak techniques
    # All string values (including nested dicts and lists) are sanitized
    try:
        sanitized_params = sanitize_research_params(validated_params, strict=False)
        logger.info(
            f"Executing research tool '{input.tool}' for project {input.project_id} "
            f"with validated and sanitized params"
        )
    except HTTPException:
        # Re-raise HTTPExceptions from sanitization (prompt injection detected)
        raise
    except Exception:
        # Unexpected error during sanitization. Fires before any charge; the exception
        # text stays in the log, never in the response (final review M1).
        logger.exception(f"Sanitization error for {input.tool}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Couldn't validate the research inputs. Please try again.",
        )

    # AUTO-POPULATION: Competitive Analysis competitors from client profile
    if input.tool == "competitive_analysis":
        # If competitors not provided or empty, auto-populate — in priority order:
        # 1. client.competitors (fastest)
        # 2. Most recent determine_competitors research result (fallback when
        #    auto-save to client profile failed or client object is stale)
        if not sanitized_params.get("competitors"):
            competitors_found: list = []
            if client.competitors and isinstance(client.competitors, list):
                competitors_found = client.competitors[:5]
                logger.info(
                    f"Auto-populated {len(competitors_found)} competitors from client profile"
                )
            else:
                # Fallback: read from the most recent determine_competitors result
                try:
                    from backend.models import ResearchResult as _RR

                    dc_result = (
                        db.query(_RR)
                        .filter(
                            _RR.client_id == input.client_id,
                            _RR.tool_name == "determine_competitors",
                            _RR.status == "completed",
                            _RR.is_deleted.is_(False),
                        )
                        .order_by(_RR.created_at.desc())
                        .first()
                    )
                    if dc_result and dc_result.data:
                        raw = dc_result.data.get("primary_competitors", [])
                        extracted: list[str] = []
                        for c in raw:
                            if isinstance(c, dict):
                                # "name" is the canonical field; "company" is a fallback
                                name = c.get("name") or c.get("company") or ""
                                if isinstance(name, str):
                                    name = name.strip()
                                else:
                                    name = ""
                            elif isinstance(c, str):
                                name = c.strip()
                            else:
                                name = ""  # skip dicts-without-name, ints, None, etc.
                            if 2 <= len(name) <= 200:
                                extracted.append(name)
                        competitors_found = extracted[:5]
                        if competitors_found:
                            logger.info(
                                f"Auto-populated {len(competitors_found)} competitors "
                                f"from determine_competitors research result (client.competitors was empty)"
                            )
                except Exception as _ce:
                    logger.warning(
                        f"Failed to read determine_competitors result for auto-population: {_ce}"
                    )

            if competitors_found:
                sanitized_params["competitors"] = competitors_found
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "Competitive Analysis requires competitor names. "
                        "Run the Determine Competitors tool first, or add "
                        "competitors to the client profile manually."
                    ),
                )

    cached_result = None  # Track whether we got a cache hit (for credit refund logic)
    credits_deducted = False  # True only once deduct_credits succeeded (refund guard)
    try:
        # PERFORMANCE: Check cache before executing expensive research ($300-600 per call)
        # Cache key includes tool name, client ID, and param hash for uniqueness
        cache_key = research_cache_key(input.tool, input.client_id, sanitized_params, client)

        cached_result = (
            research_cache.get_by_key(cache_key)
            if research_cache and not input.force_refresh
            else None
        )

        if cached_result:
            result = cached_result
            logger.info(
                f"Research cache HIT for {input.tool} (client {input.client_id}) "
                f"- saved {tool.credits} credits"
            )
        else:
            # CREDIT DEDUCTION: Deduct credits before executing expensive research tool
            credit_cost = get_research_tool_cost(input.tool)
            try:
                credit_service.deduct_credits(
                    db=db,
                    user_id=current_user.id,
                    amount=credit_cost,
                    description=f"Research tool: {tool.label}",
                    reference_id=input.project_id,
                    reference_type="research",
                )
                credits_deducted = True
                logger.info(
                    f"Deducted {credit_cost} credits from user {current_user.id} for {input.tool}"
                )
            except InsufficientCreditsError:
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail=f"Insufficient credits. Required: {credit_cost} credits for {tool.label}. "
                    f"Your balance: {credit_service.pool_balance(db)} credits. "
                    "Please purchase more credits.",
                )

            # Execute research tool via service with sanitized params
            result = await research_service.execute_research_tool(
                db=db,
                project_id=input.project_id,
                client_id=input.client_id,
                tool_name=input.tool,
                params=sanitized_params,
            )

            # Cache successful results for 48 hours
            if result["success"] and research_cache:
                research_cache.put_by_key(cache_key, result)
                logger.debug(f"Cached research result for {input.tool} (48hr TTL)")

                # Store cache_key in database for tracking
                if "result_id" in result.get("metadata", {}):
                    from backend.models import ResearchResult

                    result_id = result["metadata"]["result_id"]
                    db_result = (
                        db.query(ResearchResult).filter(ResearchResult.id == result_id).first()
                    )
                    if db_result:
                        db_result.cache_key = cache_key
                        db.commit()

            logger.info(
                f"Research cache MISS for {input.tool} (client {input.client_id}) "
                f"- executed {tool.credits} credits"
            )

        if not result["success"]:
            # Log detailed error information for debugging
            logger.error(
                f"Research tool {input.tool} failed: {result.get('error', 'Unknown')} "
                f"Metadata: {result.get('metadata', {})}"
            )

            error_msg = result.get("error", "Unknown error")
            metadata = result.get("metadata", {})

            # CREDIT REFUND: the deducted credits bought a failed/blocked result, so refund
            # them for ANY success=False outcome (blocked, validation, OR a genuine execution
            # failure) — not just the blocked subcase. This MUST happen here: the HTTPException
            # raised below is caught by `except HTTPException`, which re-raises WITHOUT
            # refunding, so a tool that *returns* success=False (rather than raising) would
            # otherwise silently charge the customer 50-300 credits for a failed run
            # (AUDIT-01 finding #7 / Bug #245). Credits are only deducted on a cache MISS.
            refund = _refund_failed_run(
                db,
                str(current_user.id),
                input.tool,
                tool.label,
                input.project_id,
                charged=credits_deducted,
            )

            # Classify the failure into the right status code (refund already done above).
            # Only a service-authored validation/prerequisite block (explicit
            # ``metadata["blocked"]``) is the caller's to fix -> 400 with its message, which is
            # written for users. The classification never inspects the error text: anything
            # else is a server-side execution failure -> 500 with friendly copy, because
            # ``error_msg`` can be raw exception text.
            if metadata.get("blocked"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=error_msg,
                )

            # #324: the run completed but found nothing - a result problem, not a server fault.
            if metadata.get("empty_result"):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=_empty_result_detail(refund),
                )

            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=_friendly_failure_detail(
                    tool.label, get_research_tool_cost(input.tool), refund
                ),
            )

        # Auto-save competitors to client profile if determine_competitors tool was run
        if input.tool == "determine_competitors" and input.client_id:
            try:
                data = result.get("metadata", {}).get("data", {})
                primary_competitors = data.get("primary_competitors", [])

                if primary_competitors:
                    # Extract competitor names, filtering out any null/empty values
                    competitor_names = [
                        name
                        for name in (
                            comp.get("name") if isinstance(comp, dict) else comp
                            for comp in primary_competitors
                        )
                        if name and isinstance(name, str) and name.strip()
                    ][
                        :5
                    ]  # Max 5 after filtering

                    if competitor_names:
                        client = crud.get_client(db, input.client_id)
                        if client:
                            client.competitors = competitor_names
                            db.commit()
                            logger.info(
                                f"Auto-updated client.competitors with {len(competitor_names)} "
                                f"competitors for client {input.client_id}"
                            )
            except Exception as e:
                # Don't fail the request if auto-save fails
                logger.error(f"Failed to auto-save competitors to client profile: {e}")

        # issue-019: write the top SEO keywords back to the client profile (merged, never replaced)
        if input.tool == "seo_keyword_research" and input.client_id:
            try:
                found = _top_seo_keywords(result.get("metadata", {}).get("data") or {})
                client = crud.get_client(db, input.client_id) if found else None
                if client:
                    merged = _merge_keywords(client.keywords, found)
                    if merged != (client.keywords or []):
                        client.keywords = merged
                        db.commit()
                        logger.info(
                            f"Auto-updated client.keywords ({len(merged)} total) "
                            f"for client {input.client_id}"
                        )
            except Exception as e:
                db.rollback()
                logger.error(f"Failed to auto-save keywords to client profile: {e}")

        # Return result in expected format
        return ResearchRunResult(
            tool=input.tool,
            outputs=result["outputs"],
            metadata={
                **result["metadata"],
                "credits": tool.credits,
                "project_id": input.project_id,
                "client_id": input.client_id,
            },
        )

    except HTTPException:
        # Re-raise HTTPException without modification (preserves status codes like 402, 404, etc.)
        raise
    except ValueError as e:
        # execute_research_tool raises ValueError for a missing project/client/tool, i.e.
        # AFTER credits were deducted: refund and show friendly copy (the text is logged only).
        logger.warning(f"Research run rejected for {input.tool}: {e}")
        refund = _refund_failed_run(
            db,
            str(current_user.id),
            input.tool,
            tool.label,
            input.project_id,
            charged=credits_deducted,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_friendly_failure_detail(tool.label, get_research_tool_cost(input.tool), refund),
        )
    except Exception as e:
        logger.error(f"Research execution failed: {str(e)}", exc_info=True)

        # CREDIT REFUND: only if credits were actually deducted (never on a cache hit).
        refund = _refund_failed_run(
            db,
            str(current_user.id),
            input.tool,
            tool.label if tool is not None else input.tool,
            input.project_id,
            charged=credits_deducted,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=_friendly_failure_detail(
                tool.label if tool is not None else input.tool,
                get_research_tool_cost(input.tool),
                refund,
            ),
        )


# ==================== Research Result Endpoints ====================


@router.get("/results/", response_model=ResearchResultListResponse)
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_all_research_results(
    request: Request,
    tool_name: Optional[str] = None,
    client_id: Optional[str] = None,
    days: Optional[int] = Query(None, ge=1, le=365),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get all research results for the current user, across all clients/projects.
    Supports filtering by tool_name, client_id, and date range (days back from now).
    """
    from backend.models import Client, ResearchResult

    # BUGS #261: never list research that was soft-deleted, nor research of a client that
    # is deleted or archived (a privacy delete with cascade=false flags only the client;
    # archiving now cascades, BUGS #329, but rows archived before that did not). The
    # per-client listing already 404s for such a client via crud.get_client, so this
    # keeps the global listing consistent with it.
    query = (
        db.query(ResearchResult)
        .join(Client, Client.id == ResearchResult.client_id)
        .filter(
            ResearchResult.user_id == current_user.id,
            ResearchResult.is_deleted.is_(False),
            Client.is_deleted.is_(False),
        )
    )
    if tool_name and tool_name != "all":
        query = query.filter(ResearchResult.tool_name == tool_name)
    if client_id and client_id != "all":
        query = query.filter(ResearchResult.client_id == client_id)
    if days:
        cutoff = datetime.utcnow() - timedelta(days=days)
        query = query.filter(ResearchResult.created_at >= cutoff)

    results = query.order_by(ResearchResult.created_at.desc()).limit(200).all()

    return ResearchResultListResponse(
        results=[ResearchResultResponse.model_validate(r) for r in results],
        total=len(results),
    )


@router.get("/results/project/{project_id}", response_model=ResearchResultListResponse)
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_project_research_results(
    request: Request,
    project_id: str,
    tool_name: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get all research results for a project.

    TR-021: User must own project to access research results.

    Args:
        project_id: Project ID
        tool_name: Optional filter by tool name

    Returns:
        List of research results for the project
    """
    project = crud.get_project(db, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if not _check_ownership("Project", project, current_user):
        raise HTTPException(status_code=403, detail="Access denied")

    results = crud.get_research_results_by_project(db, project_id, tool_name=tool_name)

    return ResearchResultListResponse(
        results=[ResearchResultResponse.model_validate(r) for r in results],
        total=len(results),
        project_id=project_id,
        client_id=project.client_id,
    )


@router.get("/results/client/{client_id}", response_model=ResearchResultListResponse)
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_client_research_results(
    request: Request,
    client_id: str,
    tool_name: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get all research results for a client.

    TR-021: User must own client to access research results.

    Args:
        client_id: Client ID
        tool_name: Optional filter by tool name

    Returns:
        List of research results for the client
    """
    client = crud.get_client(db, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    if not _check_ownership("Client", client, current_user):
        raise HTTPException(status_code=403, detail="Access denied")

    try:
        results = crud.get_research_results_by_client(db, client_id, tool_name=tool_name)
        serialized = []
        for r in results:
            try:
                serialized.append(ResearchResultResponse.model_validate(r))
            except Exception as e:
                logger.warning(f"Skipping malformed research result {r.id}: {e}")
        return ResearchResultListResponse(
            results=serialized,
            total=len(serialized),
            client_id=client_id,
            project_id=None,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching research results for client {client_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve research results")


@router.delete("/results/{result_id}", status_code=204)
@lenient_limiter.limit("100/hour")
async def delete_research_result(
    request: Request,
    result_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Delete research result.

    TR-021: User must own the result to delete it.

    Args:
        result_id: Research result ID
    """
    result = crud.get_research_result(db, result_id)
    if not result:
        raise HTTPException(status_code=404, detail="Research result not found")

    if result.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="Access denied")

    crud.delete_research_result(db, result_id)
    return None


@router.get("/results/{result_id}/output/{output_format}")
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_research_output_content(
    request: Request,
    result_id: str,
    output_format: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get the content of a research result output file.

    TR-021: User must own the result to access output files.

    Args:
        result_id: Research result ID
        output_format: Format of output file (e.g., 'markdown', 'json')

    Returns:
        File content as JSON object with 'content' field for text files,
        or parsed JSON for JSON files
    """
    # Get research result and verify ownership
    result = crud.get_research_result(db, result_id)
    if not result:
        raise HTTPException(status_code=404, detail="Research result not found")

    if result.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="Access denied")

    # Check if result has outputs
    if not result.outputs or output_format not in result.outputs:
        raise HTTPException(
            status_code=404,
            detail=f"Output format '{output_format}' not found for this result",
        )

    # Get file path
    file_path_str = result.outputs[output_format]
    file_path = Path(file_path_str)

    # Check if file exists
    if not file_path.exists():
        raise HTTPException(status_code=404, detail=f"Output file not found at: {file_path_str}")

    # Read file content
    try:
        content = file_path.read_text(encoding="utf-8")
    except Exception as e:
        logger.error(f"Error reading output file {file_path}: {e}")
        raise HTTPException(status_code=500, detail="Failed to read output file")

    # Return parsed JSON for JSON files, or raw content for other formats
    if output_format == "json":
        try:
            parsed_content = json.loads(content)
            return JSONResponse(content=parsed_content)
        except json.JSONDecodeError:
            logger.warning(f"Invalid JSON in file {file_path}, returning as text")
            return {"content": content, "format": output_format}
    else:
        return {"content": content, "format": output_format}


# ============================================================================
# PREREQUISITE CHECKING & BATCH EXECUTION ENDPOINTS
# ============================================================================


class PrerequisiteCheckRequest(BaseModel):
    """Request to check prerequisites for tools"""

    project_id: str
    tool_names: List[str]


class ToolPrerequisiteStatus(BaseModel):
    """Prerequisite status for a single tool"""

    tool_name: str
    can_run: bool
    missing_required: List[str]
    missing_recommended: List[str]
    error_message: Optional[str] = None


class PrerequisiteCheckResponse(BaseModel):
    """Response from prerequisite check"""

    tools: List[ToolPrerequisiteStatus]
    all_can_run: bool
    blocked_tools: List[str]
    ready_tools: List[str]


@router.post("/check-prerequisites", response_model=PrerequisiteCheckResponse)
@lenient_limiter.limit("100/hour")
async def check_prerequisites(
    request: Request,
    prereq_request: PrerequisiteCheckRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Check if tools can run based on prerequisites.

    Dynamically checks:
    - What's already completed in database for this project
    - What's planned in current selection
    - Which tools are blocked vs ready

    Frontend should call this BEFORE showing data collection panel.

    Args:
        prereq_request: Project ID and list of tool names to check

    Returns:
        Status for each tool including missing prerequisites
    """
    # Verify project ownership (TR-021: IDOR prevention)
    project = crud.get_project(db, prereq_request.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if not _check_ownership("project", project, current_user):
        raise HTTPException(status_code=403, detail="Access denied")

    logger.info(
        f"Checking prerequisites for {len(prereq_request.tool_names)} tools "
        f"in project {prereq_request.project_id}"
    )

    tool_statuses = []
    all_can_run = True
    blocked_tools = []
    ready_tools = []

    for tool_name in prereq_request.tool_names:
        # Check prerequisites considering both DB and planned tools
        can_run, missing_required, missing_recommended = research_service.check_prerequisites(
            db,
            prereq_request.project_id,
            tool_name,
            planned_tools=prereq_request.tool_names,  # Tools in this batch count as "planned"
        )

        # Generate error message if blocked
        error_message = None
        if not can_run:
            error_message = research_service.prerequisites.get_missing_prerequisites_message(
                tool_name, missing_required, missing_recommended
            )

        tool_status = ToolPrerequisiteStatus(
            tool_name=tool_name,
            can_run=can_run,
            missing_required=missing_required,
            missing_recommended=missing_recommended,
            error_message=error_message,
        )

        tool_statuses.append(tool_status)

        if not can_run:
            all_can_run = False
            blocked_tools.append(tool_name)
        else:
            ready_tools.append(tool_name)

    return PrerequisiteCheckResponse(
        tools=tool_statuses,
        all_can_run=all_can_run,
        blocked_tools=blocked_tools,
        ready_tools=ready_tools,
    )


# Client-specific prerequisite checking
class ClientToolStatus(BaseModel):
    """Prerequisite status for a tool for a specific client"""

    tool_name: str
    can_run: bool
    completed: bool  # Has this tool been run for this client
    missing_required: List[str]
    missing_recommended: List[str]
    last_run_at: Optional[str] = None  # ISO 8601 timestamp of last run


class ClientPrerequisiteResponse(BaseModel):
    """Response from client prerequisite check"""

    client_id: str
    tools: List[ClientToolStatus]
    completed_tools: List[str]  # All tools completed for this client


@router.get("/prerequisites/client/{client_id}", response_model=ClientPrerequisiteResponse)
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_client_prerequisites(
    request: Request,
    client_id: str,
    tool_names: Optional[str] = Query(None, description="Comma-separated tool names to check"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get prerequisite status for tools based on a specific client's completed research.

    This endpoint enables client-specific dependency tracking in the Tool Library page.
    Returns which tools have been completed for this client and what prerequisites
    are missing for tools that haven't been run yet.

    Args:
        client_id: Client ID to check research completion status
        tool_names: Optional comma-separated list of tools to check. If not provided,
                   checks all available tools.

    Returns:
        Status for each tool including whether it's been completed for this client
        and what prerequisites are missing.

    Authorization: TR-021 - User must own the client
    """
    # Verify client ownership (TR-021: IDOR prevention)
    client = crud.get_client(db, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    if not _check_ownership("client", client, current_user):
        raise HTTPException(status_code=403, detail="Access denied")

    # Determine which tools to check
    if tool_names:
        tools_to_check = [t.strip() for t in tool_names.split(",")]
    else:
        # Check all available tools
        tools_to_check = [tool.name for tool in RESEARCH_TOOLS]

    logger.info(f"Checking prerequisites for {len(tools_to_check)} tools for client {client_id}")

    # Get prerequisite status for all tools
    status_map = research_service.get_client_prerequisite_status(db, client_id, tools_to_check)

    # Build response
    tool_statuses = []
    completed_tools = []

    for tool_name, tool_status_data in status_map.items():
        tool_status = ClientToolStatus(
            tool_name=tool_name,
            can_run=tool_status_data["can_run"],
            completed=tool_status_data["completed"],
            missing_required=tool_status_data["missing_required"],
            missing_recommended=tool_status_data["missing_recommended"],
            last_run_at=tool_status_data.get("last_run_at"),
        )
        tool_statuses.append(tool_status)

        if tool_status_data["completed"]:
            completed_tools.append(tool_name)

    return ClientPrerequisiteResponse(
        client_id=client_id,
        tools=tool_statuses,
        completed_tools=completed_tools,
    )


class ExecutionOrderRequest(BaseModel):
    """Request to get execution order for tools"""

    tool_names: List[str]
    project_id: Optional[str] = None
    client_id: Optional[str] = None


class ExecutionOrderResponse(BaseModel):
    """Response with optimal execution order"""

    execution_order: List[str]
    tool_count: int
    parallel_groups: List[List[str]]
    dependency_map: Dict[str, List[str]]


@router.post("/execution-order", response_model=ExecutionOrderResponse)
@lenient_limiter.limit("1000/hour")  # Lightweight calculation endpoint
async def get_execution_order(
    request: Request,
    order_request: ExecutionOrderRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Get optimal execution order for research tools based on dependencies.

    Uses topological sort to ensure prerequisites run before dependent tools.
    This is a read-only endpoint that doesn't execute anything — just calculates order.

    project_id / client_id are accepted but reserved for future use (e.g. skipping
    tools whose results are already fresh in the DB without re-running them).

    Args:
        order_request: List of tool names and optional client/project context

    Returns:
        Optimal execution order (prerequisites first) and parallel_groups for
        concurrent frontend execution (tools in each group are independent).
    """
    from backend.services.research_prerequisites import ResearchPrerequisites

    prerequisites = ResearchPrerequisites()

    try:
        execution_order = prerequisites.get_execution_order(order_request.tool_names)
        parallel_groups = prerequisites.get_parallel_groups(order_request.tool_names)
        dependency_map = prerequisites.get_dependency_map(order_request.tool_names)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    logger.info(
        f"Calculated execution order for {len(order_request.tool_names)} tools: "
        f"{execution_order}, parallel_groups: {parallel_groups}"
    )

    return ExecutionOrderResponse(
        execution_order=execution_order,
        tool_count=len(execution_order),
        parallel_groups=parallel_groups,
        dependency_map=dependency_map,
    )


@router.post("/batch", status_code=status.HTTP_410_GONE)
async def execute_research_batch(
    current_user: User = Depends(get_current_user),
) -> None:
    """Disabled (BUGS #260): this endpoint ran research tools without charging credits.

    ``/run`` deducts credits in the router before executing and refunds on failure;
    this route called ``execute_research_tools_batch`` directly, and nothing on that
    path deducts. It also crashed on every call since b16803d (2026-03-20) — it read a
    ``tool_names`` field the request model doesn't have — which is the only reason the
    hole was latent; fixing that crash alone would have reopened it.

    Nothing in the app calls it. It answers 410 Gone, before any body validation, until
    a metered batch exists (price the plan, deduct per tool after skipping blocked
    tools, refund per failure — see TODO GAP-RESEARCH-01 F2). Authentication is still
    required, so anonymous callers get 401 rather than learning about the route.
    """
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail=(
            "Batch research is disabled. Run each tool with POST /api/research/run, "
            "which charges and refunds credits per tool."
        ),
    )


# ============================================================================
# PRICING & BUNDLE DETECTION ENDPOINTS
# ============================================================================


class PricingPreviewResponse(BaseModel):
    """Response from pricing preview endpoint"""

    base_cost: float
    discount: float
    final_cost: float
    bundle_applied: Optional[str] = None
    bundle_name: Optional[str] = None
    savings_percent: float = 0.0
    next_bundle_suggestion: Optional[Dict[str, Any]] = None


@router.get("/pricing-preview", response_model=PricingPreviewResponse)
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_pricing_preview(
    request: Request,
    tool_ids: str = Query(..., description="Comma-separated tool IDs"),
    current_user: User = Depends(get_current_user),
):
    """
    Calculate dollar cost for selected research tools with bundle detection.

    Query params:
    - tool_ids: Comma-separated tool IDs (e.g. "voice_analysis,brand_archetype")
    """
    tool_list = [tid.strip() for tid in tool_ids.split(",") if tid.strip()]

    if not tool_list:
        return PricingPreviewResponse(
            base_cost=0.0,
            discount=0.0,
            final_cost=0.0,
            bundle_applied=None,
            bundle_name=None,
            savings_percent=0.0,
            next_bundle_suggestion=None,
        )

    # Calculate base cost using dollar prices
    base_cost = sum(_get_tool_price(tid) for tid in tool_list)

    # Resolve selected tools to canonical names for bundle matching
    selected_canonical = {_canonical(tid) for tid in tool_list}

    # Check for applied bundle (largest matching bundle where all tools are selected)
    applied_bundle = None
    for bundle in sorted(_BUNDLES, key=lambda b: len(b["tools"]), reverse=True):
        bundle_canonical = {_canonical(t) for t in bundle["tools"]}
        if bundle_canonical.issubset(selected_canonical):
            applied_bundle = bundle
            break

    if applied_bundle:
        final_cost = applied_bundle["price"]
        discount = round(base_cost - final_cost, 2)
        savings_percent = round(discount / base_cost * 100, 1) if base_cost > 0 else 0.0
        bundle_applied = applied_bundle["id"]
        bundle_name = applied_bundle["name"]
    else:
        final_cost = base_cost
        discount = 0.0
        savings_percent = 0.0
        bundle_applied = None
        bundle_name = None

    # Suggest next bundle (smallest bundle that covers all selected tools + extras)
    next_suggestion = None
    if applied_bundle is None or applied_bundle["id"] != "ultimate_pack":
        for bundle in sorted(_BUNDLES, key=lambda b: b["price"]):
            if applied_bundle and bundle["price"] <= applied_bundle["price"]:
                continue
            bundle_canonical = {_canonical(t) for t in bundle["tools"]}
            if selected_canonical.issubset(bundle_canonical):
                missing = bundle_canonical - selected_canonical
                additional_cost = sum(_TOOL_PRICE_MAP.get(t, 0.0) for t in missing)
                potential_savings = round((base_cost + additional_cost) - bundle["price"], 2)
                if potential_savings > 0:
                    next_suggestion = {
                        "bundle": bundle["id"],
                        "bundle_name": bundle["name"],
                        "missing_tools": list(missing),
                        "additional_cost": round(additional_cost, 2),
                        "potential_savings": round(potential_savings, 2),
                    }
                    break

    return PricingPreviewResponse(
        base_cost=base_cost,
        discount=discount,
        final_cost=final_cost,
        bundle_applied=bundle_applied,
        bundle_name=bundle_name,
        savings_percent=savings_percent,
        next_bundle_suggestion=next_suggestion,
    )


class ResearchAnalyticsResponse(BaseModel):
    """Response from analytics endpoint"""

    total_revenue: float = 0.0
    total_api_cost: float = 0.0
    profit_margin: float = 0.0
    total_executions: int = 0
    cache_hit_rate: float = 0.0
    cache_savings: float = 0.0
    avg_cost_per_tool: float = 0.0
    top_tools: List[Dict[str, Any]] = []
    date_range: int = 90
    # issue-045: credits are what users actually pay; tool_price is deprecated (always 0).
    # Net research debits from the shared-pool credit ledger (refunds netted out).
    total_credits_spent: int = 0


def _research_credits_spent(db: Session, since: datetime) -> int:
    """Net credits spent on research since ``since``, read from the credit ledger.

    Credits are one shared pool per instance, so this sums every user's research
    debits (tool runs and client-brief research) and subtracts their refunds.
    """
    from sqlalchemy import func

    from backend.models.credit import CreditTransaction

    net = (
        db.query(func.coalesce(func.sum(CreditTransaction.amount), 0))
        .filter(
            CreditTransaction.reference_type.in_(
                ("research", "research_refund", "client_research", "client_research_refund")
            ),
            CreditTransaction.created_at >= since,
        )
        .scalar()
    )
    return max(0, -int(net or 0))


@router.get("/analytics", response_model=ResearchAnalyticsResponse)
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_research_analytics(
    request: Request,
    days: int = Query(90, ge=1, le=365, description="Date range in days"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Aggregate analytics across all research tools.

    Returns:
    - Credits spent (net research debits in the instance-wide credit ledger,
      including client-brief research, with refunds netted out)
    - Total revenue (sum of tool_price)
    - Total API costs (sum of actual_cost_usd)
    - Profit margin percentage
    - Total executions
    - Cache hit rate
    - Top tools by execution count
    - Cost efficiency metrics

    TR-021: Only returns data for current user's research results
    """
    from backend.models import ResearchResult

    cutoff_date = datetime.utcnow() - timedelta(days=days)

    # TR-021: Filter to user's research results only
    results = (
        db.query(ResearchResult)
        .filter(
            ResearchResult.user_id == current_user.id,
            ResearchResult.created_at >= cutoff_date,
        )
        .all()
    )

    credits_spent = _research_credits_spent(db, cutoff_date)

    if not results:
        # Return empty analytics if no results
        return ResearchAnalyticsResponse(
            total_revenue=0.0,
            total_api_cost=0.0,
            profit_margin=0.0,
            total_executions=0,
            cache_hit_rate=0.0,
            cache_savings=0.0,
            avg_cost_per_tool=0.0,
            top_tools=[],
            date_range=days,
            total_credits_spent=credits_spent,
        )

    # Calculate aggregates
    total_revenue = sum(r.tool_price or 0.0 for r in results)
    total_api_cost = round(sum(r.actual_cost_usd or 0.0 for r in results), 2)
    cached_count = sum(1 for r in results if getattr(r, "is_cached_result", False))

    cache_hit_rate = round(cached_count / len(results) * 100, 1) if results else 0.0
    cache_savings = round(cache_hit_rate / 100 * total_revenue, 2)
    profit_margin = (
        round((total_revenue - total_api_cost) / total_revenue * 100, 1)
        if total_revenue > 0
        else 0.0
    )
    avg_cost_per_tool = round(total_api_cost / len(results), 4) if results else 0.0

    # Group by tool_name for top tools
    tool_stats: Dict[str, Any] = {}
    for r in results:
        name = str(r.tool_name)
        if name not in tool_stats:
            tool_stats[name] = {
                "tool_name": name,
                "execution_count": 0,
                "total_revenue": 0.0,
                "total_api_cost": 0.0,
                "tool_label": _TOOL_LABEL.get(name) or str(r.tool_label or name),
            }
        tool_stats[name]["execution_count"] += 1
        tool_stats[name]["total_revenue"] += r.tool_price or 0.0
        tool_stats[name]["total_api_cost"] += r.actual_cost_usd or 0.0

    # Sort by execution count
    top_tools = sorted(tool_stats.values(), key=lambda x: x["execution_count"], reverse=True)[:10]

    return ResearchAnalyticsResponse(
        total_revenue=round(total_revenue, 2),
        total_api_cost=total_api_cost,
        profit_margin=profit_margin,
        total_executions=len(results),
        cache_hit_rate=cache_hit_rate,
        cache_savings=cache_savings,
        avg_cost_per_tool=avg_cost_per_tool,
        top_tools=top_tools,
        date_range=days,
        total_credits_spent=credits_spent,
    )
