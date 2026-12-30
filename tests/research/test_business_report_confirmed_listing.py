"""Bug #359: the Business Report reads reviews only from the client's confirmed listing.

It used to search Google Maps for "<name> near <location>" and take the first hit.
For "QA1227 Northwind Bakery" (Austin) that was Upper Crust Bakery, whose ~1,530
reviews fed a report rated "High" confidence. An operator now confirms the client's
own listing (or that it has none) and the report never searches or picks one:

- confirmed  -> reviews from that place id only
- no_listing -> no reviews, says the business has no Google listing
- never set  -> no reviews, says no listing is confirmed; confidence Low
"""

from typing import Any, Dict, List, Optional
from unittest.mock import Mock, patch

import pytest

from src.research.business_report import (
    LISTING_FOR_ANOTHER_SUBJECT,
    NO_GOOGLE_LISTING,
    NO_LISTING_CONFIRMED,
    BusinessReportTool,
)
from src.utils.google_maps_search import GoogleMapsPlace, GoogleMapsReview, PlaceWithReviews

NORTHWIND_ID = "ChIJ-northwind-bakery"
NORTHWIND = GoogleMapsPlace(
    place_id=NORTHWIND_ID,
    name="QA1227 Northwind Bakery",
    address="900 E 6th St, Austin, TX 78702",
    rating=4.6,
    reviews_count=12,
)
REVIEW = GoogleMapsReview(author="A", rating=5, text="Lovely sourdough", date="2026-12-01")
UPPER_CRUST = GoogleMapsPlace(
    place_id="ChIJ-upper-crust",
    name="Upper Crust Bakery",
    address="4508 Burnet Rd, Austin, TX 78756",
    reviews_count=1530,
)

# What Claude returns when it is handed reviews: a confident report.
CONFIDENT_ANALYSIS: Dict[str, Any] = {
    "overall_perception": "A beloved neighbourhood bakery.",
    "perception_score": 92,
    "perception_insights": [],
    "top_strengths": [],
    "customer_pain_points": [],
    "problems_solved": [],
    "confidence_level": "High",
}


def _run(
    listing: Optional[Dict[str, Any]] = None,
    reviews: Optional[List[GoogleMapsReview]] = None,
    fetched: Optional[GoogleMapsPlace] = None,
    fetch_error: Optional[Exception] = None,
) -> tuple[Any, Mock, Mock]:
    """Run the tool for QA1227 Northwind Bakery with mocked web, Maps and Claude.

    ``listing`` holds the google_* inputs the research service copies from the client.
    The Maps search, if anything called it, would return Upper Crust Bakery.
    """
    tool = BusinessReportTool(project_id="test_bug_359_confirmed")
    search = Mock()
    search.search.return_value = Mock(results=[])
    maps = Mock()
    maps.search_local_businesses.return_value = [UPPER_CRUST]
    if fetch_error is not None:
        maps.get_place_reviews.side_effect = fetch_error
    else:
        maps.get_place_reviews.return_value = PlaceWithReviews(
            place=fetched or NORTHWIND,
            reviews=reviews if reviews is not None else [REVIEW],
            total_reviews=12,
        )
    inputs: Dict[str, Any] = {"company_name": "QA1227 Northwind Bakery", "location": "Austin, TX"}
    inputs.update(listing or {})
    with (
        patch("src.research.business_report.get_search_client", return_value=search),
        patch("src.research.business_report.get_google_maps_client", return_value=maps),
        patch.object(
            BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)
        ) as claude,
    ):
        result = tool.execute(inputs)
    assert result.success, result.error
    return result, maps, claude


CONFIRMED = {
    "google_listing_status": "confirmed",
    "google_place_id": NORTHWIND_ID,
    "google_listing_name": "QA1227 Northwind Bakery",
    "google_listing_address": "900 E 6th St, Austin, TX 78702",
}


# ── Never confirmed: the reported case ───────────────────────────────────────


def test_unconfirmed_client_never_searches_maps_and_uses_no_reviews() -> None:
    result, maps, claude = _run()
    data = result.metadata["data"]

    maps.search_local_businesses.assert_not_called()
    maps.get_place_reviews.assert_not_called()
    assert data["reviews_analyzed"] == 0
    assert data["total_reviews"] is None
    assert data["average_rating"] is None
    assert data["confidence_level"] == "Low"
    assert data["review_source"] == NO_LISTING_CONFIRMED

    prompt = claude.call_args.kwargs["prompt"]
    assert "Upper Crust" not in prompt
    assert "Do not attribute" in prompt
    assert "no Google listing has been confirmed" in prompt


def test_unconfirmed_message_reaches_the_markdown_and_text_reports() -> None:
    result, _, _ = _run()
    for key in ("markdown", "txt"):
        body = open(result.outputs[key], encoding="utf-8").read()
        assert "no Google listing has been confirmed for this client" in body
        assert "Confidence Level: Low" in body.replace("**", "")


# ── Confirmed: no Google listing ─────────────────────────────────────────────


def test_business_with_no_google_listing_uses_no_reviews() -> None:
    result, maps, _ = _run({"google_listing_status": "no_listing"})
    data = result.metadata["data"]
    maps.search_local_businesses.assert_not_called()
    maps.get_place_reviews.assert_not_called()
    assert data["review_source"] == NO_GOOGLE_LISTING
    assert data["confidence_level"] == "Low"


# ── Confirmed listing ────────────────────────────────────────────────────────


def test_confirmed_listing_supplies_the_reviews() -> None:
    result, maps, claude = _run(CONFIRMED)
    data = result.metadata["data"]

    maps.search_local_businesses.assert_not_called()
    maps.get_place_reviews.assert_called_once()
    assert maps.get_place_reviews.call_args.args[0] == NORTHWIND_ID
    assert maps.get_place_reviews.call_args.kwargs["raise_errors"] is True
    assert data["reviews_analyzed"] == 1
    assert data["total_reviews"] == 12
    assert data["average_rating"] == 4.6
    assert data["confidence_level"] == "High"
    assert data["review_source"] == (
        "Google Maps listing confirmed for this client: "
        "QA1227 Northwind Bakery — 900 E 6th St, Austin, TX 78702"
    )
    assert "Lovely sourdough" in claude.call_args.kwargs["prompt"]


def test_confirmed_listing_without_saved_name_is_described_by_its_id() -> None:
    result, _, _ = _run({"google_listing_status": "confirmed", "google_place_id": NORTHWIND_ID})
    assert result.metadata["data"]["review_source"].endswith(NORTHWIND_ID)


def test_failed_review_fetch_is_reported_as_unavailable() -> None:
    result, _, _ = _run(CONFIRMED, fetch_error=RuntimeError("timeout"))
    data = result.metadata["data"]
    assert "could not be read" in data["review_source"]
    assert "not evidence that the business lacks reviews" in data["review_source"]
    assert data["confidence_level"] == "Low"


def test_listing_with_a_confirmed_zero_count_says_it_has_none() -> None:
    zero = GoogleMapsPlace(place_id=NORTHWIND_ID, name="N", address="", reviews_count=0)
    result, _, _ = _run(CONFIRMED, reviews=[], fetched=zero)
    data = result.metadata["data"]
    assert data["review_source"].endswith("has no reviews.")
    assert data["total_reviews"] == 0


@pytest.mark.parametrize("count", [None, 12])
def test_no_rows_without_a_confirmed_zero_is_unavailable(count: Optional[int]) -> None:
    fetched = GoogleMapsPlace(place_id=NORTHWIND_ID, name="N", address="", reviews_count=count)
    result, _, _ = _run(CONFIRMED, reviews=[], fetched=fetched)
    assert "could not be read" in result.metadata["data"]["review_source"]


def test_unknown_provider_total_stays_unknown_even_with_rows() -> None:
    fetched = GoogleMapsPlace(place_id=NORTHWIND_ID, name="N", address="", reviews_count=None)
    result, _, _ = _run(CONFIRMED, fetched=fetched)
    data = result.metadata["data"]
    assert data["total_reviews"] is None
    assert data["reviews_analyzed"] == 1


def test_published_total_is_never_below_the_rows_analysed() -> None:
    stale = GoogleMapsPlace(place_id=NORTHWIND_ID, name="N", address="", reviews_count=1)
    result, _, _ = _run(CONFIRMED, reviews=[REVIEW, REVIEW, REVIEW], fetched=stale)
    assert result.metadata["data"]["total_reviews"] == 3


# ── Inputs ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"google_listing_status": "maybe"}, "google_listing_status must be"),
        ({"google_listing_status": "confirmed"}, "google_place_id is required"),
        ({"google_listing_status": "confirmed", "google_place_id": "  "}, "required"),
        ({"google_place_id": 42}, "google_place_id must be a string"),
        ({"google_listing_name": "x" * 256}, "google_listing_name too long"),
        ({"google_listing_address": "x" * 501}, "google_listing_address too long"),
    ],
)
def test_listing_inputs_are_validated(extra: Dict[str, Any], message: str) -> None:
    tool = BusinessReportTool(project_id="test_bug_359_validate")
    inputs: Dict[str, Any] = {"company_name": "Acme", "location": "Austin", **extra}
    with pytest.raises(ValueError, match=message):
        tool.validate_inputs(inputs)


def test_listing_inputs_are_trimmed() -> None:
    tool = BusinessReportTool(project_id="test_bug_359_trim")
    inputs: Dict[str, Any] = {
        "company_name": "Acme",
        "location": "Austin",
        "google_listing_status": "confirmed",
        "google_place_id": "  ChIJ-x  ",
        "google_listing_name": "",
    }
    assert tool.validate_inputs(inputs)
    assert inputs["google_place_id"] == "ChIJ-x"
    assert inputs["google_listing_name"] is None


def test_listing_source_without_review_text_is_never_presented_as_reviews() -> None:
    """Defensive: synthesis never presents a listing with no review rows as reviews."""
    tool = BusinessReportTool(project_id="test_bug_359_direct")
    with patch.object(
        BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)
    ) as claude:
        report = tool._synthesize_report(
            "Acme",
            "Austin, TX",
            [],
            {"reviews": [], "review_source": "Google Maps listing confirmed for this client: Acme"},
        )
    assert report.confidence_level == "Low"
    assert report.review_source is not None
    assert report.review_source.startswith("No reviews were used")
    assert "Do not attribute" in claude.call_args.kwargs["prompt"]


# ── The listing comes from the client record, never the request ──────────────


def _client(**listing: Any) -> Mock:
    client = Mock(location="Austin, TX", business_description="", ideal_customer="")
    client.name = "QA1227 Northwind Bakery"
    client.google_listing_status = listing.get("status")
    client.google_place_id = listing.get("place_id")
    client.google_listing_name = listing.get("name")
    client.google_listing_address = listing.get("address")
    # Confirmed for the profile's own name and location unless a test says otherwise.
    client.google_listing_subject = listing.get(
        "subject", "qa1227 northwind bakery|austin tx" if listing.get("status") else None
    )
    return client


def test_research_service_passes_the_clients_confirmed_listing() -> None:
    from backend.services.research_service import research_service

    client = _client(status="confirmed", place_id=NORTHWIND_ID, name="N", address="A")
    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]), client=client, tool_name="business_report", params={}
    )
    assert inputs["google_listing_status"] == "confirmed"
    assert inputs["google_place_id"] == NORTHWIND_ID
    assert inputs["google_listing_name"] == "N"
    assert inputs["google_listing_address"] == "A"


def test_request_params_cannot_point_the_report_at_another_listing() -> None:
    from backend.routers.research import validate_research_params
    from backend.services.research_service import research_service

    smuggled = {
        "company_name": "QA1227 Northwind Bakery",
        "location": "Austin, TX",
        "google_listing_status": "confirmed",
        "google_place_id": "ChIJ-upper-crust",
    }
    params = validate_research_params("business_report", smuggled)
    assert "google_place_id" not in params
    assert "google_listing_status" not in params

    # Even unvalidated params are overridden by the client record.
    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]),
        client=_client(),
        tool_name="business_report",
        params=smuggled,
    )
    assert inputs["google_place_id"] is None
    assert inputs["google_listing_status"] is None


# ── A report on an edited name or location (Codex review of e19e6549) ────────


@pytest.mark.parametrize(
    "params",
    [
        {"location": "Round Rock, TX"},
        {"company_name": "Northwind Bakery Downtown"},
    ],
)
def test_edited_subject_does_not_use_the_profiles_listing(params: Dict[str, Any]) -> None:
    from backend.services.research_service import research_service

    client = _client(status="confirmed", place_id=NORTHWIND_ID, name="N", address="A")
    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]),
        client=client,
        tool_name="business_report",
        params=params,
    )
    assert inputs["google_listing_status"] == "other_subject"
    assert inputs["google_place_id"] is None


def test_same_subject_ignores_case_and_punctuation() -> None:
    from backend.services.research_service import research_service

    client = _client(status="confirmed", place_id=NORTHWIND_ID)
    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]),
        client=client,
        tool_name="business_report",
        params={"company_name": "qa1227 northwind bakery", "location": "austin tx"},
    )
    assert inputs["google_listing_status"] == "confirmed"
    assert inputs["google_place_id"] == NORTHWIND_ID


def test_edited_subject_without_a_listing_advises_the_profiles_subject() -> None:
    """Confirming would bind to the profile, so the advice is to run with the profile."""
    from backend.services.research_service import research_service

    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]),
        client=_client(),
        tool_name="business_report",
        params={"location": "Round Rock, TX"},
    )
    assert inputs["google_listing_status"] == "other_subject"
    assert inputs["google_place_id"] is None


def test_report_on_another_subject_uses_no_reviews_and_says_why() -> None:
    result, maps, _ = _run({"google_listing_status": "other_subject"})
    data = result.metadata["data"]
    maps.get_place_reviews.assert_not_called()
    maps.search_local_businesses.assert_not_called()
    assert data["review_source"] == LISTING_FOR_ANOTHER_SUBJECT
    assert data["confidence_level"] == "Low"
