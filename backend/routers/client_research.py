"""Client Research API — discovers business info via web search + Claude synthesis."""

import asyncio
import hashlib
import json
import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth_dependency import get_current_user
from backend.middleware.authorization import verify_client_ownership
from backend.models import User, Client, ResearchResult
from backend.schemas.client import ClientUpdate, ClientResponse
from backend.schemas.client_research_schemas import (
    ClientResearchAttachRequest,
    ClientResearchRequest,
    ClientResearchResponse,
    ClientResearchSavedResponse,
)
from backend.services import crud, credit_service
from backend.services.credit_service import InsufficientCreditsError
from backend.services.web_search_factory import get_instance_search_client
from backend.utils.http_rate_limiter import standard_limiter
from backend.utils.logger import logger
from src.agents.client_research_agent import ClientResearchAgent
from src.utils.web_search import use_search_client

router = APIRouter()

CREDIT_COST = 200

# Fallback strings emitted by _convert_to_client_brief when a field is absent.
# These must NOT be written back to the database — they would overwrite real data.
_AGENT_FALLBACKS = frozenset({"No description provided", "Not specified"})


def _meaningful(value: object) -> bool:
    """True only for non-empty values that aren't agent placeholder fallbacks."""
    if not value:
        return False
    if isinstance(value, str) and value in _AGENT_FALLBACKS:
        return False
    return True


def _found_anything(brief: Any) -> bool:
    """True when research discovered at least one real business detail (issue-020).

    Tone and target platforms are ignored: the agent can default them without any evidence.
    """
    text_fields = (
        brief.business_description,
        brief.industry,
        brief.ideal_customer,
        brief.main_problem_solved,
        brief.main_cta,
        brief.measurable_results,
        brief.founder_name,
    )
    list_fields = (
        brief.keywords,
        brief.competitors,
        brief.customer_pain_points,
        brief.customer_questions,
        brief.key_phrases,
        brief.brand_personality,
    )
    return any(_meaningful(v) for v in text_fields) or any(bool(v) for v in list_fields)


def _refund_run(db: Session, user_id: str, subject: str) -> bool:
    """Refund the research charge. Returns False (and logs) if the refund itself failed."""
    try:
        credit_service.refund_credits(
            db=db,
            user_id=user_id,
            amount=CREDIT_COST,
            description=f"Refund: client research failed for {subject}",
            reference_type="client_research_refund",
        )
        return True
    except Exception as refund_err:
        logger.error(f"Credit refund failed for user {user_id}: {refund_err}")
        return False


def _failure_detail(what: str, refunded: bool) -> str:
    """User-facing failure copy: what failed and what happened to the credits."""
    if refunded:
        return f"{what} Your {CREDIT_COST} credits were refunded."
    return (
        f"{what} We could not refund your {CREDIT_COST} credits automatically - "
        "please contact support."
    )


CLIENT_RESEARCH_TOOL = "client_research"


def _save_research_result(
    db: Session,
    *,
    user_id: str,
    client_id: str,
    brief: Dict[str, Any],
    confidence: Dict[str, float],
    sources: List[str],
    duration_seconds: Optional[float],
) -> ResearchResult:
    """Save a paid client-research result as a research result row for the client.

    Never double-records: the same brief for the same client returns the existing row.
    The credit charge is already in the ledger (reference_type client_research); this row
    only keeps the output so Research Results can list it (QA-1223).
    """
    fingerprint = hashlib.sha256(
        json.dumps(brief, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    existing = (
        db.query(ResearchResult)
        .filter(
            ResearchResult.client_id == client_id,
            ResearchResult.tool_name == CLIENT_RESEARCH_TOOL,
            ResearchResult.cache_key == fingerprint,
            ResearchResult.is_deleted.is_(False),
        )
        .first()
    )
    if existing:
        return existing
    row = ResearchResult(
        id=f"res-{uuid.uuid4().hex[:12]}",
        user_id=user_id,
        client_id=client_id,
        project_id=None,
        tool_name=CLIENT_RESEARCH_TOOL,
        tool_label="Client Research",
        tool_price=None,
        params={},
        outputs={},
        data={"brief": brief, "confidence": confidence, "sources": sources},
        status="completed",
        duration_seconds=duration_seconds,
        cache_key=fingerprint,
        created_at=datetime.utcnow(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _save_best_effort(db: Session, **kwargs: Any) -> None:
    """Saving the output must never fail a run the user already paid for."""
    try:
        _save_research_result(db, **kwargs)
    except Exception as save_err:
        db.rollback()
        logger.error(f"Saving client research result failed: {save_err}", exc_info=True)


_NOTHING_FOUND = "No business details were found for this name and location."
_RESEARCH_CRASHED = "Client research failed."


@router.post("/brief", response_model=ClientResearchResponse)
@standard_limiter.limit("10/hour")
async def research_client_brief(
    request: Request,
    body: ClientResearchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Research a business from name + location and return a pre-populated brief draft.
    Does not save to the database — callers review and apply selected fields.
    Costs 200 credits.
    """
    user_id = str(current_user.id)
    if body.client_id:
        # Refuse before charging when the client is not the caller's.
        await verify_client_ownership(request, body.client_id, db, current_user)
    try:
        credit_service.deduct_credits(
            db=db,
            user_id=user_id,
            amount=CREDIT_COST,
            description=f"Client brief research: {body.name}",
            reference_type="client_research",
        )
    except InsufficientCreditsError:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=(
                f"Insufficient credits. Required: {CREDIT_COST} credits. "
                f"Your balance: {credit_service.pool_balance(db)} credits. "
                "Please purchase more credits."
            ),
        )

    try:
        agent = ClientResearchAgent()
        with use_search_client(get_instance_search_client(db)):
            result = await agent.run(
                business_name=body.name,
                location=body.location,
                website=body.website,
            )
    except Exception as e:
        logger.error(f"Client research failed for '{body.name}': {e}", exc_info=True)
        refunded = _refund_run(db, user_id, body.name)
        raise HTTPException(
            status_code=500,
            detail=_failure_detail(_RESEARCH_CRASHED + " Please try again.", refunded),
        )

    if not _found_anything(result.brief):
        # issue-020: an all-"Not found" result is no result - refund like Task 3's empty runs.
        logger.warning(f"Client research for '{body.name}' found nothing; failing the run")
        refunded = _refund_run(db, user_id, body.name)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_failure_detail(
                f"{_NOTHING_FOUND} Check the spelling or add the business website and try again.",
                refunded,
            ),
        )

    brief_dict = result.brief.model_dump(mode="json")
    if body.client_id:
        _save_best_effort(
            db,
            user_id=user_id,
            client_id=body.client_id,
            brief=brief_dict,
            confidence=result.confidence,
            sources=result.sources,
            duration_seconds=result.duration_seconds,
        )

    return ClientResearchResponse(
        brief=brief_dict,
        confidence=result.confidence,
        sources=result.sources,
        duration_seconds=result.duration_seconds,
        stub_mode=result.stub_mode,
        warning=result.warning,
        credit_cost=CREDIT_COST,
    )


@router.post("/clients/{client_id}/apply", response_model=ClientResponse)
@standard_limiter.limit("10/hour")
async def research_and_apply(
    request: Request,
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    client: Client = Depends(verify_client_ownership),
):
    """
    Research an existing client by name + location and patch their record with
    all discovered non-null fields. Costs 200 credits.
    """
    client_location = str(client.location) if client.location else None
    if not client_location:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Client location is required for research. Please add a location first.",
        )

    user_id = str(current_user.id)
    try:
        credit_service.deduct_credits(
            db=db,
            user_id=user_id,
            amount=CREDIT_COST,
            description=f"Client brief research: {client.name}",
            reference_type="client_research",
        )
    except InsufficientCreditsError:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=f"Insufficient credits. Required: {CREDIT_COST} credits.",
        )

    try:
        agent = ClientResearchAgent()
        with use_search_client(get_instance_search_client(db)):
            result = await agent.run(business_name=str(client.name), location=client_location)
    except Exception as e:
        logger.error(f"Client research failed for client {client_id}: {e}", exc_info=True)
        refunded = _refund_run(db, user_id, client_id)
        raise HTTPException(
            status_code=500,
            detail=_failure_detail(_RESEARCH_CRASHED + " Please try again.", refunded),
        )

    brief = result.brief

    if not _found_anything(brief):
        logger.warning(f"Client research for client {client_id} found nothing; failing the run")
        refunded = _refund_run(db, user_id, client_id)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=_failure_detail(
                f"{_NOTHING_FOUND} Check the client name and location and try again.", refunded
            ),
        )

    # Build update with only genuinely discovered fields (preserve existing client data).
    # _meaningful() filters out empty values AND agent fallback placeholders like
    # "No description provided" that appear when a field wasn't found in search results.
    update_data: dict = {}
    if _meaningful(brief.business_description):
        update_data["business_description"] = brief.business_description
    if _meaningful(brief.industry):
        update_data["industry"] = brief.industry
    if brief.keywords:
        update_data["keywords"] = brief.keywords
    if brief.competitors:
        update_data["competitors"] = brief.competitors
    if _meaningful(brief.ideal_customer):
        update_data["ideal_customer"] = brief.ideal_customer
    if _meaningful(brief.main_problem_solved):
        update_data["main_problem_solved"] = brief.main_problem_solved
    if brief.customer_pain_points:
        update_data["customer_pain_points"] = brief.customer_pain_points
    if brief.customer_questions:
        update_data["customer_questions"] = brief.customer_questions
    if brief.tone_preference:
        update_data["tone_preference"] = brief.tone_preference.value
    if brief.brand_personality:
        update_data["brand_personality"] = brief.brand_personality
    if brief.key_phrases:
        update_data["key_phrases"] = brief.key_phrases
    if brief.target_platforms:
        update_data["platforms"] = [p.value for p in brief.target_platforms]
    if _meaningful(brief.main_cta):
        update_data["main_cta"] = brief.main_cta
    if _meaningful(brief.measurable_results):
        update_data["measurable_results"] = brief.measurable_results
    if _meaningful(brief.founder_name):
        update_data["founder_name"] = brief.founder_name

    client_update = ClientUpdate(**update_data)
    updated = crud.update_client(db, client_id, client_update)
    if not updated:
        raise HTTPException(status_code=404, detail="Client not found")

    _save_best_effort(
        db,
        user_id=user_id,
        client_id=client_id,
        brief=brief.model_dump(mode="json"),
        confidence=result.confidence,
        sources=result.sources,
        duration_seconds=result.duration_seconds,
    )

    return ClientResponse.model_validate(updated)


#: Size caps for a saved brief (final review M2). A real brief is a few KB; the body as
#: a whole is capped at ``ATTACH_MAX_BODY_BYTES`` by the request-size middleware.
ATTACH_MAX_BRIEF_CHARS = 100_000
ATTACH_MAX_SOURCES = 200
ATTACH_MAX_SOURCE_CHARS = 2_048
ATTACH_MAX_CONFIDENCE_KEYS = 200
ATTACH_TOO_LARGE = "This research result is too large to save."


def _attach_too_large(body: ClientResearchAttachRequest) -> bool:
    """Whether a brief to save exceeds the size caps.

    Args:
        body: The attach request.

    Returns:
        True when the serialised brief, the source list or the confidence map is too big.
    """
    if len(body.sources) > ATTACH_MAX_SOURCES or len(body.confidence) > ATTACH_MAX_CONFIDENCE_KEYS:
        return True
    if any(len(src) > ATTACH_MAX_SOURCE_CHARS for src in body.sources):
        return True
    return len(json.dumps(body.brief, default=str)) > ATTACH_MAX_BRIEF_CHARS


@router.post("/clients/{client_id}/result", response_model=ClientResearchSavedResponse)
@standard_limiter.limit("20/hour")
async def save_client_research_result(
    request: Request,
    client_id: str,
    body: ClientResearchAttachRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    client: Client = Depends(verify_client_ownership),
) -> ClientResearchSavedResponse:
    """
    Save an already-paid research brief (from POST /brief) against a client created after the
    research ran, so it appears in Research Results. No credits charged; saving the same brief
    again returns the existing row. An oversized brief is refused with 413 (ownership is
    checked first, by the dependency).
    """
    if _attach_too_large(body):
        raise HTTPException(status_code=413, detail=ATTACH_TOO_LARGE)
    row = _save_research_result(
        db,
        user_id=str(current_user.id),
        client_id=client_id,
        brief=body.brief,
        confidence=body.confidence,
        sources=body.sources,
        duration_seconds=body.duration_seconds,
    )
    return ClientResearchSavedResponse(id=str(row.id))


# ── Download endpoint ─────────────────────────────────────────────────────


class BriefDownloadRequest(BaseModel):
    brief: Dict[str, Any]  # snake_case ClientBrief fields (from /brief response)
    confidence: Dict[str, float] = {}
    format: Literal["md", "docx", "pdf"] = "md"
    company_name: Optional[str] = None  # used to name the downloaded file


def _brief_error_fields(exc: Exception) -> list[str]:
    """Return the field names a pydantic validation error points at (never the values).

    Args:
        exc: The exception raised while converting the brief.

    Returns:
        De-duplicated dotted field names; empty when ``exc`` is not a validation error
        (or, for a wrapped one, carries no usable locations).
    """
    from pydantic import ValidationError

    if not isinstance(exc, ValidationError):
        return []
    names: list[str] = []
    for err in exc.errors():
        name = ".".join(str(part) for part in err.get("loc", ()))
        if name and name not in names:
            names.append(name)
    return names


_DOWNLOAD_MEDIA_TYPES = {
    "md": "text/markdown",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


@router.post("/brief/download")
@standard_limiter.limit("20/hour")
async def download_brief(
    request: Request,
    body: BriefDownloadRequest,
    current_user: User = Depends(get_current_user),
) -> Response:
    """
    Generate and download a client brief document in the requested format.
    No credits charged — the brief data was already paid for by /brief.
    Document generation runs in a thread pool to avoid blocking the event loop.
    """
    from src.agents.brief_parser import BriefParserAgent
    from src.utils.brief_document_generator import (
        generate_docx,
        generate_markdown,
        generate_pdf,
    )

    # Reconstruct ClientBrief from the dict returned by /brief
    # Strip nulls so _convert_to_client_brief uses its defaults
    clean = {k: v for k, v in body.brief.items() if v is not None and v != ""}
    parser = BriefParserAgent()
    try:
        brief = parser._convert_to_client_brief(clean)
    except Exception as exc:
        logger.exception("Brief download: invalid brief data")
        fields = _brief_error_fields(exc)
        detail = "Invalid brief data. Check the brief fields and try again."
        if fields:
            detail = (
                f"Invalid brief data in: {', '.join(fields)}. Check those fields and try again."
            )
        raise HTTPException(status_code=422, detail=detail)

    fmt = body.format
    try:
        if fmt == "md":
            # Markdown is fast pure-Python — no thread needed
            data = generate_markdown(brief, body.confidence)
        elif fmt == "docx":
            # python-docx is sync I/O — offload to thread
            data = await asyncio.to_thread(generate_docx, brief, body.confidence)
        else:
            # reportlab is CPU-bound — offload to thread
            data = await asyncio.to_thread(generate_pdf, brief, body.confidence)
    except Exception:
        logger.exception(f"Brief document generation failed ({fmt})")
        raise HTTPException(status_code=500, detail="Document generation failed. Please try again.")

    safe_name = (body.company_name or brief.company_name or "client-brief").replace(" ", "_")
    filename = f"{safe_name}_brief.{fmt}"
    media_type = _DOWNLOAD_MEDIA_TYPES[fmt]

    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
