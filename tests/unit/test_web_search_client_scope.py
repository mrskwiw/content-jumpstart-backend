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


# ── Task 23: the instance client injected for a run feeds every search reader ──

INSTANCE_SERP = "instance-serpapi-key"  # pragma: allowlist secret


def test_injected_instance_keys_reach_fallback_providers():
    """A run client built from the stored instance keys carries every provider's key,
    so fallback dispatch uses the instance keys, not only the deploy env."""
    client = WebSearchClient(
        provider="brave",
        api_key=USER_KEY,
        provider_keys={"tavily": "instance-tavily", "serpapi": INSTANCE_SERP},
    )
    assert client._provider_keys == {
        "brave": USER_KEY,
        "tavily": "instance-tavily",
        "serpapi": INSTANCE_SERP,
    }


def test_generation_live_data_uses_the_injected_instance_keys():
    from src.utils import web_search_context

    assert web_search_context._get_available_clients() == []
    run_client = WebSearchClient(
        provider="tavily",
        api_key="instance-tavily",  # pragma: allowlist secret
        provider_keys={"serpapi": INSTANCE_SERP},  # pragma: allowlist secret
    )
    with web_search.use_search_client(run_client):
        clients = web_search_context._get_available_clients()
    assert [(c.provider, c.api_key) for c in clients] == [
        ("tavily", "instance-tavily"),
        ("serpapi", INSTANCE_SERP),
    ]
    assert web_search_context._get_available_clients() == []


def test_maps_client_uses_the_injected_serpapi_key_without_caching_it(monkeypatch):
    from src.utils import google_maps_search

    monkeypatch.setattr(google_maps_search, "_default_client", None)
    run_client = WebSearchClient(provider="serpapi", api_key=INSTANCE_SERP)
    with web_search.use_search_client(run_client):
        assert google_maps_search.get_google_maps_client().api_key == INSTANCE_SERP
    # Nothing module-global kept the instance key: a later deletion takes effect.
    assert google_maps_search._default_client is None
    assert google_maps_search.get_google_maps_client().api_key != INSTANCE_SERP
