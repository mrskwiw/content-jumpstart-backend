"""Bug #359: Business Report must only use a review source that is the client's own business.

The tool used to take the first Google Maps hit for "<name> near <location>" with no
check. For the new client "QA1227 Northwind Bakery" (Austin) that was Upper Crust
Bakery, whose ~1,530 reviews then fed a report rated "High" confidence.

A listing is used only when its name matches the client AND its website or address
matches. Otherwise the report says no reviews were found and its confidence is Low.
"""

from typing import Any, Dict, List, Optional
from unittest.mock import Mock, patch

import pytest

from src.research.business_report import BusinessReportTool, _listing_matches, _names_match
from src.utils.google_maps_search import GoogleMapsPlace, GoogleMapsReview, PlaceWithReviews

UPPER_CRUST = GoogleMapsPlace(
    place_id="ChIJ-upper-crust",
    name="Upper Crust Bakery",
    address="4508 Burnet Rd, Austin, TX 78756",
    rating=4.7,
    reviews_count=1530,
    website="https://www.uppercrustbakery.com/",
)

UPPER_CRUST_REVIEW = GoogleMapsReview(
    author="Reviewer",
    rating=5,
    text="Decades of the best kolaches on Burnet Road",
    date="2026-11-01",
)

# What Claude returns when it is handed reviews: a confident report.
CONFIDENT_ANALYSIS: Dict[str, Any] = {
    "overall_perception": "A beloved neighbourhood bakery with decades of heritage.",
    "perception_score": 92,
    "perception_insights": [],
    "top_strengths": [],
    "customer_pain_points": [],
    "problems_solved": [],
    "confidence_level": "High",
}


def _maps_client(places: List[GoogleMapsPlace], reviews: List[GoogleMapsReview]) -> Mock:
    maps = Mock()
    maps.search_local_businesses.return_value = places
    maps.get_place_reviews.side_effect = lambda place_id, max_reviews=50: PlaceWithReviews(
        place=next(p for p in places if p.place_id == place_id),
        reviews=reviews,
        total_reviews=len(reviews),
    )
    return maps


def _run(
    company_name: str,
    location: str,
    places: List[GoogleMapsPlace],
    reviews: Optional[List[GoogleMapsReview]] = None,
    website: Optional[str] = None,
) -> tuple[Any, Mock, Mock]:
    """Run the tool with mocked search, maps and Claude. Returns (result, maps, claude)."""
    tool = BusinessReportTool(project_id="test_bug_359")
    search = Mock()
    search.search.return_value = Mock(results=[])
    maps = _maps_client(places, reviews if reviews is not None else [UPPER_CRUST_REVIEW])
    inputs: Dict[str, Any] = {"company_name": company_name, "location": location}
    if website is not None:
        inputs["website"] = website
    with (
        patch("src.research.business_report.get_search_client", return_value=search),
        patch("src.research.business_report.get_google_maps_client", return_value=maps),
        patch.object(
            BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)
        ) as claude,
    ):
        result = tool.execute(inputs)
    return result, maps, claude


# ── The reported case ────────────────────────────────────────────────────────


def test_client_with_no_real_listing_gets_no_reviews_and_low_confidence() -> None:
    """QA1227 Northwind Bakery: the only Maps hit is another bakery in the same city."""
    result, maps, claude = _run("QA1227 Northwind Bakery", "Austin, TX", [UPPER_CRUST])

    assert result.success, result.error
    data = result.metadata["data"]

    # Another business's reviews are never fetched or analysed.
    maps.get_place_reviews.assert_not_called()
    assert data["reviews_analyzed"] == 0
    assert data["total_reviews"] is None
    assert data["average_rating"] is None

    # Nothing from Upper Crust reaches the model.
    prompt = claude.call_args.kwargs["prompt"]
    assert "Upper Crust" not in prompt
    assert "kolaches" not in prompt
    assert "No Google Maps listing matched" in prompt

    # The report says so and cannot claim High confidence.
    assert data["confidence_level"] == "Low"
    assert "No reviews were found" in data["review_source"]


def test_no_reviews_message_reaches_the_markdown_and_text_reports() -> None:
    result, _, _ = _run("QA1227 Northwind Bakery", "Austin, TX", [UPPER_CRUST])
    markdown = open(result.outputs["markdown"], encoding="utf-8").read()
    text = open(result.outputs["txt"], encoding="utf-8").read()
    for body in (markdown, text):
        assert "No reviews were found" in body
        assert "Confidence Level: Low" in body.replace("**", "")


# ── Listings that do match ───────────────────────────────────────────────────


def test_matching_name_and_address_uses_the_reviews() -> None:
    result, maps, claude = _run("Upper Crust Bakery", "Austin, TX", [UPPER_CRUST])

    assert result.success, result.error
    data = result.metadata["data"]
    maps.get_place_reviews.assert_called_once()
    assert data["reviews_analyzed"] == 1
    assert data["total_reviews"] == 1530
    assert data["confidence_level"] == "High"
    assert "Upper Crust Bakery" in data["review_source"]
    assert "kolaches" in claude.call_args.kwargs["prompt"]


def test_matching_name_and_website_is_enough_without_an_address_match() -> None:
    moved = GoogleMapsPlace(
        place_id="ChIJ-moved",
        name="Upper Crust Bakery",
        address="",
        rating=4.7,
        reviews_count=1530,
        website="https://uppercrustbakery.com/menu",
    )
    result, maps, _ = _run(
        "Upper Crust Bakery", "Austin, TX", [moved], website="www.uppercrustbakery.com"
    )
    assert result.metadata["data"]["reviews_analyzed"] == 1
    maps.get_place_reviews.assert_called_once()


def test_same_name_in_another_city_is_rejected() -> None:
    elsewhere = GoogleMapsPlace(
        place_id="ChIJ-portland",
        name="Upper Crust Bakery",
        address="12 Main St, Portland, OR 97201",
        rating=4.1,
        reviews_count=80,
    )
    result, maps, _ = _run("Upper Crust Bakery", "Austin, TX", [elsewhere])
    maps.get_place_reviews.assert_not_called()
    assert result.metadata["data"]["reviews_analyzed"] == 0
    assert result.metadata["data"]["confidence_level"] == "Low"


def test_first_matching_candidate_is_chosen_over_an_earlier_wrong_one() -> None:
    northwind = GoogleMapsPlace(
        place_id="ChIJ-northwind",
        name="Northwind Bakery",
        address="900 E 6th St, Austin, TX 78702",
        rating=4.4,
        reviews_count=37,
    )
    result, maps, _ = _run("Northwind Bakery", "Austin, TX", [UPPER_CRUST, northwind])
    maps.get_place_reviews.assert_called_once()
    assert maps.get_place_reviews.call_args.args[0] == "ChIJ-northwind"
    assert result.metadata["data"]["total_reviews"] == 37


def test_matched_listing_with_no_reviews_still_reports_no_reviews_and_low() -> None:
    northwind = GoogleMapsPlace(
        place_id="ChIJ-northwind",
        name="Northwind Bakery",
        address="900 E 6th St, Austin, TX 78702",
        rating=None,
        reviews_count=0,
    )
    result, _, _ = _run("Northwind Bakery", "Austin, TX", [northwind], reviews=[])
    data = result.metadata["data"]
    assert data["reviews_analyzed"] == 0
    assert data["confidence_level"] == "Low"
    assert "No reviews were found" in data["review_source"]


# ── Matching rules ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("client", "listing", "expected"),
    [
        ("Northwind Bakery", "Northwind Bakery", True),
        ("Joe's Coffee", "Joes Coffee", True),
        ("Acme Coffee Co", "Acme Coffee Roasters", True),
        ("The Bakery", "The Bakery", True),
        ("Cascade Family Dentistry LLC", "Cascade Family Dentistry", True),
        ("QA1227 Northwind Bakery", "Upper Crust Bakery", False),
        ("Northwind Bakery", "Upper Crust Bakery", False),
        ("Acme Coffee", "Starbucks", False),
        ("The Bakery", "Upper Crust Bakery", False),
        ("Northwind Bakery", "", False),
    ],
)
def test_names_match(client: str, listing: str, expected: bool) -> None:
    assert _names_match(client, listing) is expected


@pytest.mark.parametrize(
    ("location", "address", "website", "listing_site", "expected"),
    [
        ("Austin, TX", "4508 Burnet Rd, Austin, TX 78756", None, None, True),
        ("austin tx", "4508 Burnet Rd, Austin, TX 78756", None, None, True),
        ("Austin, TX", "12 Main St, Portland, OR 97201", None, None, False),
        ("Austin, TX", "", None, None, False),
        ("Austin, TX", "", "uppercrust.com", "https://www.uppercrust.com/", True),
        ("Austin, TX", "", "uppercrust.com", "https://othercrust.com/", False),
        ("Austin, TX", "", None, "https://www.uppercrust.com/", False),
    ],
)
def test_listing_matches_requires_address_or_website(
    location: str,
    address: str,
    website: Optional[str],
    listing_site: Optional[str],
    expected: bool,
) -> None:
    place = GoogleMapsPlace(
        place_id="x", name="Upper Crust Bakery", address=address, website=listing_site
    )
    assert _listing_matches("Upper Crust Bakery", location, website, place) is expected


def test_listing_with_wrong_name_is_rejected_even_when_address_matches() -> None:
    assert _listing_matches("QA1227 Northwind Bakery", "Austin, TX", None, UPPER_CRUST) is False


def test_website_input_is_validated() -> None:
    tool = BusinessReportTool(project_id="test_bug_359_validate")
    inputs: Dict[str, Any] = {"company_name": "Acme", "location": "Austin", "website": 42}
    with pytest.raises(ValueError, match="website"):
        tool.validate_inputs(inputs)
    inputs = {"company_name": "Acme", "location": "Austin", "website": "x" * 501}
    with pytest.raises(ValueError, match="website"):
        tool.validate_inputs(inputs)
    inputs = {"company_name": "Acme", "location": "Austin", "website": "  acme.com  "}
    assert tool.validate_inputs(inputs)
    assert inputs["website"] == "acme.com"


# ── Edge paths ───────────────────────────────────────────────────────────────


def test_location_without_a_city_word_never_matches_by_address() -> None:
    place = GoogleMapsPlace(place_id="x", name="Northwind Bakery", address="Austin, TX")
    assert _listing_matches("Northwind Bakery", ", TX", None, place) is False


def test_matched_listing_without_a_place_id_uses_no_reviews_and_is_low() -> None:
    no_id = GoogleMapsPlace(
        place_id="",
        name="Northwind Bakery",
        address="900 E 6th St, Austin, TX 78702",
        rating=4.4,
        reviews_count=37,
    )
    result, maps, claude = _run("Northwind Bakery", "Austin, TX", [no_id])
    data = result.metadata["data"]
    maps.get_place_reviews.assert_not_called()
    assert data["reviews_analyzed"] == 0
    assert data["confidence_level"] == "Low"
    assert data["review_source"].startswith("No reviews were found")
    assert "Northwind Bakery" in data["review_source"]
    assert "Do not attribute" in claude.call_args.kwargs["prompt"]


def test_failed_maps_search_says_so_and_is_low() -> None:
    tool = BusinessReportTool(project_id="test_bug_359_maps_error")
    search = Mock()
    search.search.return_value = Mock(results=[])
    maps = Mock()
    maps.search_local_businesses.side_effect = RuntimeError("SerpAPI down")
    with (
        patch("src.research.business_report.get_search_client", return_value=search),
        patch("src.research.business_report.get_google_maps_client", return_value=maps),
        patch.object(BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)),
    ):
        result = tool.execute({"company_name": "Northwind Bakery", "location": "Austin, TX"})
    data = result.metadata["data"]
    assert data["confidence_level"] == "Low"
    assert data["review_source"] == "No reviews were found: the Google Maps search failed."
