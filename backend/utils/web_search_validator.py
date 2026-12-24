"""Web Search Configuration Validator

Validates that web search API keys are configured before allowing
research tools that require real web data to execute.
"""

from sqlalchemy.orm import Session
from typing import Dict, Tuple

from ..services import settings_service


def is_web_search_configured(db: Session) -> Tuple[bool, str]:
    """
    Check if the instance has web search configured (real API key, not stub).

    Keys are per instance (#345, Task 23): the stored instance setting, else the
    deploy-time env, both resolved by ``settings_service.get_web_search_config``.

    Args:
        db: Database session

    Returns:
        Tuple of (is_configured, provider_name or error_message)

    Examples:
        >>> is_configured, msg = is_web_search_configured(db)
        >>> if is_configured:
        ...     print(f"Using {msg}")  # "brave" or "tavily"
        ... else:
        ...     print(f"Error: {msg}")  # Error message
    """
    config = settings_service.get_web_search_config(db)
    provider = config["provider"]

    if provider == "stub":
        if not any(config.get(f"{p}_api_key") for p in ("brave", "tavily", "serpapi")):
            return (
                False,
                "No web search API key found. Ask an admin to configure a provider "
                "(Brave, Tavily, or SerpAPI) in Settings → Integrations.",
            )
        return (
            False,
            "Web search provider is set to 'stub'. Ask an admin to select Brave, Tavily, "
            "or SerpAPI in Settings → Integrations.",
        )

    labels = {"brave": "Brave Search", "tavily": "Tavily Search", "serpapi": "SerpAPI"}
    if provider in labels:
        if not config.get(f"{provider}_api_key"):
            return (
                False,
                f"{labels[provider]} selected but no API key configured. Ask an admin to "
                "add the key in Settings → Integrations.",
            )
        return True, provider

    # Unknown provider
    return False, f"Unknown web search provider: {provider}"


def get_web_search_setup_instructions() -> Dict[str, Dict[str, str]]:
    """
    Get setup instructions for web search API providers.

    Returns:
        Dictionary with provider setup information
    """
    return {
        "brave": {
            "name": "Brave Search API",
            "url": "https://brave.com/search/api/",
            "pricing": "$5/month for 2,000 queries",
            "free_tier": "Yes - 2,000 queries/month",
            "setup": "1. Sign up at brave.com/search/api/\n2. Get API key from dashboard\n3. Add to Settings page",
        },
        "tavily": {
            "name": "Tavily Search API",
            "url": "https://tavily.com/",
            "pricing": "$0.001 per search",
            "free_tier": "Yes - 1,000 searches/month",
            "setup": "1. Sign up at tavily.com\n2. Get API key from dashboard\n3. Add to Settings page",
        },
    }
