"""API endpoints for settings and integrations (web search is per instance, admin-set)"""

import os
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..database import get_db
from ..services import audit_service, settings_service
from backend.middleware.auth_dependency import get_current_user
from ..models.user import User
from backend.routers.admin_users import require_admin
from backend.utils.http_rate_limiter import WRITE_LIMIT, standard_limiter
from backend.utils.logger import logger

router = APIRouter(prefix="/api/settings", tags=["settings"])


# ===== Schemas =====


KeySource = Literal["app", "environment"]


class WebSearchConfigResponse(BaseModel):
    """The instance's web search configuration (shared by every user; never the keys)"""

    provider: str = Field(..., description="Active provider: brave, tavily, serpapi, or stub")
    brave_api_key_configured: bool = Field(..., description="Whether Brave API key is set")
    tavily_api_key_configured: bool = Field(..., description="Whether Tavily API key is set")
    serpapi_api_key_configured: bool = Field(..., description="Whether SerpAPI key is set")
    brave_api_key_source: Optional[KeySource] = Field(
        None,
        description="Where the Brave key comes from: 'app' (saved by an admin), "
        "'environment' (deploy-time env var) or null (not configured)",
    )
    tavily_api_key_source: Optional[KeySource] = Field(
        None, description="Where the Tavily key comes from: 'app', 'environment' or null"
    )
    serpapi_api_key_source: Optional[KeySource] = Field(
        None, description="Where the SerpAPI key comes from: 'app', 'environment' or null"
    )
    can_edit: bool = Field(
        False, description="Whether the caller may change these settings (admins only)"
    )

    class Config:
        json_schema_extra = {
            "example": {
                "provider": "brave",
                "brave_api_key_configured": True,
                "tavily_api_key_configured": False,
                "serpapi_api_key_configured": False,
                "can_edit": True,
            }
        }


class WebSearchConfigUpdate(BaseModel):
    """Update web search configuration"""

    provider: str = Field(..., description="Provider: brave, tavily, serpapi, or stub")
    brave_api_key: Optional[str] = Field(None, description="Brave Search API key (optional)")
    tavily_api_key: Optional[str] = Field(None, description="Tavily API key (optional)")
    serpapi_api_key: Optional[str] = Field(None, description="SerpAPI key (optional)")

    class Config:
        json_schema_extra = {
            "example": {
                "provider": "brave",
                "brave_api_key": "<your-brave-api-key>",  # pragma: allowlist secret
                "tavily_api_key": None,
                "serpapi_api_key": None,
            }
        }


class TestConnectionRequest(BaseModel):
    """Test web search connection"""

    provider: str = Field(..., description="Provider to test: brave, tavily, or serpapi")
    api_key: Optional[str] = Field(
        default=None,
        description="API key to test. Omit to test the instance's current key.",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "provider": "brave",
                "api_key": "<your-provider-api-key>",  # pragma: allowlist secret
            }
        }


class TestConnectionResponse(BaseModel):
    """Connection test result"""

    success: bool = Field(..., description="Whether connection test succeeded")
    message: str = Field(..., description="Result message")
    provider: str = Field(..., description="Provider tested")
    results_count: Optional[int] = Field(
        None, description="Number of results returned (if successful)"
    )

    class Config:
        json_schema_extra = {
            "example": {
                "success": True,
                "message": "Successfully connected to Brave Search API",
                "provider": "brave",
                "results_count": 10,
            }
        }


class IntegrationStatusResponse(BaseModel):
    """Integration availability status"""

    web_search: bool = Field(..., description="Whether any web search provider is configured")
    brave: bool = Field(..., description="Whether Brave Search is configured")
    tavily: bool = Field(..., description="Whether Tavily is configured")
    serpapi: bool = Field(..., description="Whether SerpAPI is configured")
    dataforseo: bool = Field(..., description="Whether DataForSEO Trends fallback is configured")
    anthropic: bool = Field(
        default=False,
        description="Whether the platform's Anthropic key (the generation engine) is configured",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "web_search": True,
                "brave": True,
                "tavily": False,
                "serpapi": False,
                "dataforseo": False,
            }
        }


# ===== Endpoints =====


def _config_response(config: dict, user: User) -> WebSearchConfigResponse:
    """Response for the instance config: flags and sources, never a key."""
    fields: dict = {"provider": config["provider"], "can_edit": bool(user.is_superuser)}
    for name in settings_service.WEB_SEARCH_PROVIDERS:
        fields[f"{name}_api_key_configured"] = bool(config.get(f"{name}_api_key"))
        fields[f"{name}_api_key_source"] = config.get(f"{name}_api_key_source")
    return WebSearchConfigResponse(**fields)


@router.get("/web-search", response_model=WebSearchConfigResponse)
async def get_web_search_config(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """
    Get the instance's web search configuration (any signed-in user).

    Returns the provider, whether each key is configured and where it comes from (saved
    in the app or the deploy environment), and whether the caller may change it. Never
    returns the keys themselves.
    """
    config = settings_service.get_web_search_config(db)
    return _config_response(config, current_user)


@router.post(
    "/web-search",
    response_model=WebSearchConfigResponse,
    responses={403: {"description": "Admin privileges required"}},
)
async def update_web_search_config(
    update: WebSearchConfigUpdate,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Update the instance's web search configuration (admins only).

    - Set provider (brave, tavily, serpapi, or stub)
    - Update API keys (encrypted in the database, shared by every user)
    - Empty string removes the stored key; null leaves it unchanged
    """
    # Validate provider
    if update.provider not in ["brave", "tavily", "serpapi", "stub"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provider must be 'brave', 'tavily', 'serpapi', or 'stub'",
        )

    config = settings_service.set_web_search_config(
        db,
        provider=update.provider,
        brave_api_key=update.brave_api_key,
        tavily_api_key=update.tavily_api_key,
        serpapi_api_key=update.serpapi_api_key,
    )
    # Who and which provider; which keys were saved or removed, never a key value.
    changed = [
        f"{name} key {'saved' if value else 'removed'}"
        for name, value in (
            ("brave", update.brave_api_key),
            ("tavily", update.tavily_api_key),
            ("serpapi", update.serpapi_api_key),
        )
        if value is not None
    ]
    audit_service.record(
        db,
        current_user,
        action="Updated web search settings",
        action_type="update",
        resource_type="settings",
        resource_name="Web search",
        details="; ".join([f"Provider: {update.provider}", *changed]),
    )

    return _config_response(config, current_user)


@router.post(
    "/web-search/test",
    response_model=TestConnectionResponse,
    responses={403: {"description": "Admin privileges required"}},
)
# Admin only (Task 23): it stores nothing, but open to everyone it would let any user
# drive the server as a key-testing proxy, or spend the instance key. Also metered.
@standard_limiter.limit(WRITE_LIMIT)
async def test_web_search_connection(
    request: Request,
    test_request: TestConnectionRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Test web search API connection (admins only).

    Makes a test query to verify the API key works. The key is the one in the request
    or, when omitted, the instance's current key (stored, else deploy env; Bug #317), so
    a saved key can be tested without retyping it. Never saves anything.
    """
    from src.utils.web_search import WebSearchClient

    if test_request.provider not in ["brave", "tavily", "serpapi"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provider must be 'brave', 'tavily', or 'serpapi' for testing",
        )

    api_key = (test_request.api_key or "").strip()
    if not api_key:
        stored = settings_service.get_web_search_config(db)
        api_key = str(stored.get(f"{test_request.provider}_api_key") or "")
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No {test_request.provider.title()} API key is saved; enter one to test it",
        )

    label = test_request.provider.title()
    try:
        # Create temporary client with the key under test
        client = WebSearchClient(provider=test_request.provider, api_key=api_key)
        response = client.search("test query", max_results=5)
    except Exception as e:
        # Never echo the exception: provider errors can carry the key (SerpAPI puts it
        # in the URL) or library internals.
        logger.warning(
            "Web search connection test failed for %s: %s",
            test_request.provider,
            type(e).__name__,
        )
        return TestConnectionResponse(
            success=False,
            message=f"Couldn't connect to {label}. Check the key and try again.",
            provider=test_request.provider,
            results_count=0,
        )

    # Check if we got real results (not stub fallback)
    if response.results and response.results[0].source == test_request.provider:
        return TestConnectionResponse(
            success=True,
            message=f"Successfully connected to {label} Search API",
            provider=test_request.provider,
            results_count=len(response.results),
        )
    return TestConnectionResponse(
        success=False,
        message=f"API key may be invalid - received stub results instead of {test_request.provider} results",
        provider=test_request.provider,
        results_count=0,
    )


@router.delete(
    "/web-search/keys/{provider}",
    responses={
        403: {"description": "Admin privileges required"},
        404: {"description": "No key is saved in the app for this provider"},
    },
)
async def delete_web_search_key(
    provider: str,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Delete the instance's stored API key for a provider (admins only).

    A deploy-time env key is not stored, so it is not deleted here; after the stored key
    is removed it applies again (shown as configured from the environment).

    Args:
        provider: "brave", "tavily" or "serpapi"
    """
    if provider not in ["brave", "tavily", "serpapi"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provider must be 'brave', 'tavily', or 'serpapi'",
        )

    if not settings_service.delete_web_search_key(db, provider):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No {provider.title()} API key is saved in the app",
        )

    audit_service.record(
        db,
        current_user,
        action="Deleted web search API key",
        action_type="delete",
        resource_type="settings",
        resource_name=f"{provider.title()} API key",
        details=f"Provider: {provider}",
    )
    return {"message": f"{provider.title()} API key deleted successfully"}


@router.get("/integrations/status", response_model=IntegrationStatusResponse)
async def get_integrations_status(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """
    Get integration availability status for research tools.

    Returns which integrations are configured and available for use.
    Used by frontend to disable tools that require missing integrations.
    """
    from backend.config import settings as app_settings

    # The instance's web search configuration (stored, else deploy env)
    config = settings_service.get_web_search_config(db)

    # Check if API keys are configured (non-empty strings)
    brave_configured = bool(config.get("brave_api_key", ""))
    tavily_configured = bool(config.get("tavily_api_key", ""))
    serpapi_configured = bool(config.get("serpapi_api_key", ""))

    # DataForSEO is env-var only — not stored per-user in the database
    dataforseo_configured = bool(app_settings.DATAFORSEO_LOGIN and app_settings.DATAFORSEO_PASSWORD)

    # web_search is true if ANY web search provider is configured
    web_search = brave_configured or tavily_configured or serpapi_configured

    return IntegrationStatusResponse(
        web_search=web_search,
        brave=brave_configured,
        tavily=tavily_configured,
        serpapi=serpapi_configured,
        dataforseo=dataforseo_configured,
        anthropic=bool(
            getattr(app_settings, "ANTHROPIC_API_KEY", "") or os.getenv("ANTHROPIC_API_KEY")
        ),
    )
