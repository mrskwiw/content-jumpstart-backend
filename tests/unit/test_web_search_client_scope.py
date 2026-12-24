"""#345: a user's search client, injected for one research run, never reaches another
run or a caller with no user context (those get the deploy-time env only)."""

import contextvars

import pytest

from src.utils import web_search
from src.utils.web_search import WebSearchClient, get_search_client, set_default_client

USER_KEY = "user-a-brave-key"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def _no_deploy_keys(monkeypatch):
    for name in ("BRAVE_API_KEY", "TAVILY_API_KEY", "SERPAPI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(web_search, "_default_client", None, raising=False)


def test_client_injected_in_one_run_is_not_seen_outside_it():
    user_client = WebSearchClient(provider="brave", api_key=USER_KEY)

    def research_run():
        set_default_client(user_client)
        return get_search_client()

    assert contextvars.copy_context().run(research_run) is user_client
    # Another request / background job: deploy-time env only (none here, so stub).
    other = get_search_client()
    assert other is not user_client
    assert other.api_key != USER_KEY and other.provider == "stub"


def test_use_search_client_restores_the_previous_client():
    user_client = WebSearchClient(provider="brave", api_key=USER_KEY)
    with web_search.use_search_client(user_client):
        assert get_search_client() is user_client
    after = get_search_client()
    assert after is not user_client and after.api_key != USER_KEY
