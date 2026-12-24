"""Bug #307 (Platform Strategy): an empty tool output must never be Completed/billed.

QA saw Platform Strategy runs marked Completed with outputs ``{}``. Root cause: the
audience-behaviour step swallowed API failures (``fallback_on_error=[]``), every later step
then ran on nothing, and the tool reported success with an empty analysis.
"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from backend.services.research_service import ResearchService
from src.research.platform_strategy import PlatformStrategist

INPUTS = {
    "business_description": "B2B SaaS that automates sales prospecting for mid-market teams.",
    "target_audience": "Sales directors at companies with 50-500 employees.",
    "business_name": "SalesFlow",
}


@pytest.fixture
def strategist():
    with patch("src.research.platform_strategy.get_research_client", return_value=Mock()):
        tool = PlatformStrategist(project_id="p-307")
    return tool


def test_tool_fails_when_audience_analysis_api_call_fails(strategist):
    """An API failure in step 1 is a failed run with a reason, not an empty success."""
    with patch("src.research.base.get_research_client", side_effect=RuntimeError("API down")):
        result = strategist.execute(INPUTS)

    assert result.success is False
    assert result.outputs == {}
    assert "API down" in (result.error or "")


def test_tool_fails_when_no_platform_recommendations_are_produced(strategist):
    """Every step 'succeeding' with nothing in it must still fail the run."""
    with (
        patch.object(PlatformStrategist, "_call_claude_api", return_value=[]),
        patch.object(PlatformStrategist, "_research_platform_demographics", return_value=""),
    ):
        result = strategist.execute(INPUTS)

    assert result.success is False
    assert "no platform" in (result.error or "").lower()


class _EmptySuccessTool:
    """A tool that claims success but produced no output files."""

    def __init__(self, project_id: str):
        pass

    def execute(self, inputs):
        return SimpleNamespace(
            success=True,
            error=None,
            outputs={},
            metadata={"data": {}, "duration_seconds": 1.0},
            executed_at=datetime.utcnow(),
            tool_name="platform_strategy",
        )


class _GoodTool(_EmptySuccessTool):
    def execute(self, inputs):
        result = super().execute(inputs)
        result.outputs = {"json": "data/research/x.json"}
        result.metadata = {"data": {"quantity": 1}, "duration_seconds": 1.0}
        return result


async def _run_service(tool_cls):
    service = ResearchService()
    db = Mock()
    project = Mock(id="proj", user_id="u", client_id="cli", platforms=[])
    client = Mock(id="cli", business_description="d", ideal_customer="i")
    client.name = "Acme"
    with (
        patch("backend.services.research_service.crud") as crud,
        patch("backend.services.research_service.RESEARCH_TOOLS_AVAILABLE", True),
        patch.dict(
            "backend.services.research_service.RESEARCH_TOOL_MAP", {"platform_strategy": tool_cls}
        ),
        patch.object(ResearchService, "check_client_prerequisites", return_value=(True, [], [])),
        patch.object(ResearchService, "_prepare_inputs", return_value={}),
        patch.object(ResearchService, "_fetch_prerequisite_data", return_value={}),
        patch(
            "backend.services.research_service.run_in_threadpool",
            new=AsyncMock(side_effect=lambda f, *a: f(*a)),
        ),
        patch("backend.services.research_service.invalidate_cache"),
        # The Mock db can't serve the instance web-search read (Task 23).
        patch("backend.services.web_search_factory.get_instance_search_client"),
    ):
        crud.get_project.return_value = project
        crud.get_client.return_value = client
        result = await service.execute_research_tool(db, "proj", "cli", "platform_strategy")
    saved = db.add.call_args[0][0]
    return result, saved, crud


@pytest.mark.asyncio
async def test_service_marks_empty_success_failed_with_reason():
    result, saved, crud = await _run_service(_EmptySuccessTool)

    assert result["success"] is False  # the router refunds on success=False
    assert result["error"] == (
        "This run failed: Platform Strategy finished without producing any output. "
        "Please try again."
    )
    assert saved.status == "failed"
    assert saved.error_message
    crud.update_client_recommended_platforms.assert_not_called()


@pytest.mark.asyncio
async def test_service_persists_valid_output_as_completed():
    result, saved, _ = await _run_service(_GoodTool)

    assert result["success"] is True
    assert saved.status == "completed"
    assert saved.outputs == {"json": "data/research/x.json"}
