"""Regression tests: Business Report review formatting must tolerate any rating (#325)."""

from typing import Any

import pytest

from src.research.business_report import BusinessReportTool, _star_count


@pytest.mark.parametrize("rating", [4.5, "4", None, "n/a", 7, -1])
def test_format_reviews_accepts_any_rating(rating: Any) -> None:
    tool = BusinessReportTool.__new__(BusinessReportTool)
    out = tool._format_reviews([{"rating": rating, "text": "t"}])
    assert isinstance(out, str)
    assert 0 <= out.count("⭐") <= 5


def test_star_count_rounds_and_clamps() -> None:
    assert _star_count(4.5) in (4, 5)
    assert _star_count("4") == 4
    assert _star_count(None) == 0
    assert _star_count("n/a") == 0
    assert _star_count(7) == 5
    assert _star_count(-1) == 0
