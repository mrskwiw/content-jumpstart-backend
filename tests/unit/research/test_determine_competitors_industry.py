"""Determine Competitors infers a missing industry instead of searching 'General business' (#324)."""

from typing import Any, Dict
from unittest.mock import Mock, patch

import pytest

from src.models.determine_competitors_models import DetermineCompetitorsReport
from src.research.determine_competitors import CompetitorDeterminer

DESC = (
    "We build project management software that helps remote teams plan sprints, track tasks "
    "and report progress to stakeholders without endless status meetings."
)


@pytest.fixture
def tool() -> CompetitorDeterminer:
    return CompetitorDeterminer(project_id="test_industry")


def _run(tool: CompetitorDeterminer, inputs: Dict[str, Any]) -> DetermineCompetitorsReport:
    with (
        patch.object(tool, "_discover_competitors_with_ai") as discover,
        patch.object(tool, "_analyze_competitive_landscape", return_value="summary"),
        patch.object(tool, "_identify_market_gaps", return_value=[]),
        patch.object(tool, "_generate_positioning_recommendation", return_value="pos"),
    ):
        discover.return_value = {"primary": [], "emerging": []}
        report = tool.run_analysis(inputs)
        _run.discover_args = discover.call_args  # type: ignore[attr-defined]
        return report


def test_missing_industry_is_inferred_not_general_business(tool: CompetitorDeterminer) -> None:
    with patch.object(tool, "_call_claude_api", return_value="Project management software"):
        report = _run(tool, {"business_description": DESC, "industry": None})
    assert report.industry == "Project management software"
    assert "General business" not in report.industry
    # the industry that drives the search query is the inferred one
    assert _run.discover_args.args[1] == "Project management software"  # type: ignore[attr-defined]


def test_search_query_contains_inferred_industry(tool: CompetitorDeterminer) -> None:
    search = Mock()
    search.search.return_value = Mock(results=[])
    with (
        patch("src.research.determine_competitors.get_search_client", return_value=search),
        patch.object(tool, "_call_claude_api", return_value={"primary": [], "emerging": []}),
    ):
        tool._discover_competitors_with_ai(DESC, "Project management software", "Acme", None)
    assert "Project management software" in search.search.call_args.args[0]


def test_provided_industry_skips_inference(tool: CompetitorDeterminer) -> None:
    with patch.object(tool, "_call_claude_api") as api:
        report = _run(tool, {"business_description": DESC, "industry": "B2B SaaS"})
    assert report.industry == "B2B SaaS"
    api.assert_not_called()


def test_infer_industry_falls_back_when_model_fails(tool: CompetitorDeterminer) -> None:
    with patch.object(tool, "_call_claude_api", side_effect=RuntimeError("boom")):
        assert tool._infer_industry(DESC) == "Not specified"
    with patch.object(tool, "_call_claude_api", return_value="   "):
        assert tool._infer_industry(DESC) == "Not specified"


def test_infer_industry_cleans_and_bounds_answer(tool: CompetitorDeterminer) -> None:
    with patch.object(
        tool, "_call_claude_api", return_value='"Project management software."\nextra'
    ):
        assert tool._infer_industry(DESC) == "Project management software"
    with patch.object(tool, "_call_claude_api", return_value="a very long rambling answer " * 5):
        assert len(tool._infer_industry(DESC).split()) <= 6
