"""
Wire-contract tests for /api/costs (BUGS #253).

The cost response schemas aliased only some of their fields to camelCase, so the
API emitted a mix (`totalInputTokens` next to `total_cost_usd`). The frontend
reads camelCase only, so `costs.totalCostUsd` was undefined:
  - Project Detail crashed into the error boundary (`undefined.toFixed`)
  - the Dashboard's 30-day spend silently read $0

These tests pin the contract: every key the cost endpoints emit, nested ones
included, is camelCase, and the totals carry real values.
"""

import re
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest

from backend.models import Run

CAMEL_CASE = re.compile(r"^[a-z][a-zA-Z0-9]*$")


def _non_camel_keys(payload: Any, path: str = "") -> list[str]:
    """Return the dotted path of every dict key in ``payload`` that is not camelCase."""
    bad: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            here = f"{path}.{key}" if path else key
            if not CAMEL_CASE.match(key):
                bad.append(here)
            bad.extend(_non_camel_keys(value, here))
    elif isinstance(payload, list):
        for index, item in enumerate(payload):
            bad.extend(_non_camel_keys(item, f"{path}[{index}]"))
    return bad


@pytest.fixture
def costed_run(db_session, test_project):
    """A completed run on ``test_project`` with real token and cost data."""
    run = Run(
        id=f"run-{uuid.uuid4().hex[:12]}",
        project_id=test_project.id,
        status="completed",
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
        total_input_tokens=1200,
        total_output_tokens=800,
        total_cache_creation_tokens=100,
        total_cache_read_tokens=400,
        total_cost_usd=1.25,
        estimated_cost_usd=1.10,
    )
    db_session.add(run)
    db_session.commit()
    return run


def test_project_costs_are_all_camel_case(client, test_user_headers, test_project, costed_run):
    resp = client.get(f"/api/costs/project/{test_project.id}", headers=test_user_headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert _non_camel_keys(body) == []
    # The exact fields ProjectCostSummary.tsx reads
    assert body["totalCostUsd"] == pytest.approx(1.25)
    assert body["totalCacheReadTokens"] == 400
    assert body["totalGenerationCostUsd"] == pytest.approx(1.25)
    assert body["totalResearchCostUsd"] == pytest.approx(0.0)


def test_run_costs_are_all_camel_case(client, test_user_headers, costed_run):
    resp = client.get(f"/api/costs/run/{costed_run.id}", headers=test_user_headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert _non_camel_keys(body) == []
    assert body["totalCostUsd"] == pytest.approx(1.25)
    assert body["totalCacheReadTokens"] == 400
    assert "startedAt" in body


def test_user_cost_summary_is_all_camel_case(client, test_user_headers, costed_run):
    resp = client.get("/api/costs/summary", params={"days": 30}, headers=test_user_headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert _non_camel_keys(body) == []
    # Dashboard.tsx's 30-day spend tile reads this field
    assert body["totalCostUsd"] == pytest.approx(1.25)
    assert body["topProjects"], "the costed project should appear in topProjects"
    assert body["topProjects"][0]["costUsd"] == pytest.approx(1.25)


def test_research_costs_are_all_camel_case(client, test_user_headers, test_client):
    resp = client.get(f"/api/costs/research/{test_client.id}", headers=test_user_headers)

    assert resp.status_code == 200, resp.text
    assert _non_camel_keys(resp.json()) == []


def test_research_costs_aggregate_per_tool(
    client, db_session, test_user, test_user_headers, test_client
):
    """With real results: per-tool breakdown is camelCase and totals are summed."""
    from backend.models import ResearchResult

    for tool, cost, tokens in [
        ("seo_keyword_research", 0.40, (1000, 500)),
        ("seo_keyword_research", 0.60, (2000, 500)),
        ("brand_archetype", 0.25, (800, 200)),
    ]:
        db_session.add(
            ResearchResult(
                id=f"res-{uuid.uuid4().hex[:12]}",
                user_id=test_user.id,
                client_id=test_client.id,
                tool_name=tool,
                tool_label=tool.replace("_", " ").title(),
                input_tokens=tokens[0],
                output_tokens=tokens[1],
                actual_cost_usd=cost,
            )
        )
    db_session.commit()

    resp = client.get(f"/api/costs/research/{test_client.id}", headers=test_user_headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert _non_camel_keys(body) == []
    assert body["totalResearchTools"] == 3
    assert body["totalActualCostUsd"] == pytest.approx(1.25)
    # Business pricing is untracked since Bug #51 — null, not a fabricated number
    assert body["totalBusinessPriceUsd"] is None
    assert body["priceDifferenceUsd"] is None

    by_tool = {row["toolName"]: row for row in body["toolsBreakdown"]}
    assert by_tool["seo_keyword_research"]["executionCount"] == 2
    assert by_tool["seo_keyword_research"]["totalActualCost"] == pytest.approx(1.0)
    assert by_tool["seo_keyword_research"]["totalTokens"] == 4000
    assert by_tool["brand_archetype"]["totalBusinessPrice"] is None
