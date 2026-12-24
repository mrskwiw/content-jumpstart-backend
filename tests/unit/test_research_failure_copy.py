"""Failure copy helpers: credit wording and user-safe error text (#325)."""

import pytest

from backend.routers.research import _friendly_failure_detail
from backend.schemas.research_schemas import GENERIC_RUN_FAILURE_MESSAGE, public_error_message


def test_detail_wording_matches_refund_outcome() -> None:
    assert "were refunded" in _friendly_failure_detail("Tool", 50, "refunded")
    not_charged = _friendly_failure_detail("Tool", 50, "not_charged")
    assert "No credits were charged" in not_charged and "refunded" not in not_charged
    failed = _friendly_failure_detail("Tool", 50, "refund_failed")
    assert "contact support" in failed and "were refunded" not in failed


@pytest.mark.parametrize(
    "stored, expected",
    [
        (None, None),
        ("", None),
        ("TypeError: can't multiply sequence", GENERIC_RUN_FAILURE_MESSAGE),
        ("This run failed: no output was produced.", "This run failed: no output was produced."),
    ],
)
def test_public_error_message(stored: str | None, expected: str | None) -> None:
    assert public_error_message(stored) == expected
