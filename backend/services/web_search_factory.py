"""Factory for the instance's web search client (#345, Task 23: keys are per instance)."""

from sqlalchemy.orm import Session
from src.utils.web_search import WebSearchClient
from . import settings_service


def get_instance_search_client(db: Session) -> WebSearchClient:
    """
    Build a web search client from the instance's web-search configuration.

    Every key is the stored instance setting, else the deploy-time env
    (``settings_service.get_web_search_config``). Built fresh on every call, so a save
    applies to the next run; inject it for one run with ``use_search_client``.

    Args:
        db: Database session

    Returns:
        Configured WebSearchClient (stub when the active provider has no key)
    """
    config = settings_service.get_web_search_config(db)

    provider = config["provider"]
    keys = {
        name: config[f"{name}_api_key"]
        for name in settings_service.WEB_SEARCH_PROVIDERS
        if config.get(f"{name}_api_key")
    }
    api_key = keys.get(provider)

    # No key for the active provider: stub mode.
    if not api_key:
        provider = "stub"

    return WebSearchClient(provider=provider, api_key=api_key, provider_keys=keys)
