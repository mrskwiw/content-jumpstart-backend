"""Bug #359: Business Report must only use a review source that is the client's own business.

The tool used to take the first Google Maps hit for "<name> near <location>" with no
check. For the new client "QA1227 Northwind Bakery" (Austin) that was Upper Crust
Bakery, whose ~1,530 reviews then fed a report rated "High" confidence.

A listing is used only when its name matches the client AND its website or address
matches. Otherwise the report says no reviews were found and its confidence is Low.
"""

import dataclasses
from typing import Any, Dict, List, Optional
from unittest.mock import Mock, patch

import pytest

from src.research.business_report import (
    MAPS_SEARCH_FAILED,
    BusinessReportTool,
    _listing_matches,
    _names_match,
    _websites_match,
)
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
    maps.get_place_reviews.side_effect = lambda place_id, max_reviews=50, **_kw: PlaceWithReviews(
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
    assert "no Google Maps listing matched this business" in prompt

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
    # Codex review: 37 reviews exist, they just weren't retrieved. Say that, not "has no reviews".
    assert data["review_source"].startswith("No reviews were used")
    assert "could not be retrieved" in data["review_source"]
    assert "has no reviews" not in data["review_source"]
    assert data["total_reviews"] == 37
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
    assert data["review_source"] == MAPS_SEARCH_FAILED
    assert "no google maps listing matched" not in data["review_source"].lower()


# ── Codex adversarial review of e97667e8 ─────────────────────────────────────

NORTHWIND_DENTAL = GoogleMapsPlace(
    place_id="ChIJ-northwind-dental",
    name="Northwind Dental",
    address="210 Congress Ave, Austin, TX 78701",
    reviews_count=88,
    website="https://northwinddental.com/",
)
NORTHWIND_BAKERY = GoogleMapsPlace(
    place_id="ChIJ-northwind-bakery",
    name="Northwind Bakery",
    address="900 E 6th St, Austin, TX 78702",
    reviews_count=12,
    website="https://northwindbakery.com/",
)


@pytest.mark.parametrize(
    "client, listing",
    [
        ("Northwind Bakery", "Northwind Dental"),
        ("Northwind Bakery", "Northwind Plumbing"),
        ("Northwind Plumbing", "Northwind Bakery"),
        ("Acme Coffee", "Acme Dental"),
        ("東京", "大阪"),
    ],
)
def test_names_with_conflicting_words_do_not_match(client: str, listing: str) -> None:
    assert _names_match(client, listing) is False


@pytest.mark.parametrize(
    "client, listing",
    [
        ("Joe's Cafe", "Joes Coffee"),
        ("Joe's Coffee", "Joe's Coffee Roasters"),
        ("Café Bleu", "Cafe Bleu"),
        ("東京", "東京"),
        ("Northwind", "Northwind Bakery"),
    ],
)
def test_equivalent_names_match(client: str, listing: str) -> None:
    assert _names_match(client, listing) is True


def test_same_city_lookalike_listed_first_loses_to_the_clients_own_listing() -> None:
    result, maps, _ = _run("Northwind Bakery", "Austin, TX", [NORTHWIND_DENTAL, NORTHWIND_BAKERY])
    maps.get_place_reviews.assert_called_once()
    assert maps.get_place_reviews.call_args.args[0] == "ChIJ-northwind-bakery"
    assert "Northwind Bakery" in result.metadata["data"]["review_source"]


def test_same_city_lookalike_alone_is_not_used() -> None:
    result, maps, _ = _run("Northwind Bakery", "Austin, TX", [NORTHWIND_DENTAL])
    maps.get_place_reviews.assert_not_called()
    assert result.metadata["data"]["confidence_level"] == "Low"


def test_exact_name_outranks_a_contained_name() -> None:
    longer = GoogleMapsPlace(
        place_id="ChIJ-longer", name="Northwind Bakery Outlet", address="1 Oak St, Austin, TX"
    )
    _, maps, _ = _run("Northwind Bakery", "Austin, TX", [longer, NORTHWIND_BAKERY])
    assert maps.get_place_reviews.call_args.args[0] == "ChIJ-northwind-bakery"


@pytest.mark.parametrize(
    "location, address, expected",
    [
        ("Portland, ME", "1 Congress St, Portland, OR 97201", False),
        ("Portland, Maine", "1 Congress St, Portland, ME 04101", True),
        ("Austin, TX", "500 Austin Ave, Waco, TX 76701", False),
        ("Austin", "500 Austin Ave, Waco, TX 76701", False),
        ("Austin, TX", "500 Main St, Austin, TX 78701, United States", True),
        ("Austin, USA", "500 Main St, Austin, TX 78701", True),
        ("London, UK", "10 Downing St, London SW1A 2AA", True),
        ("London, UK", "1 Dundas St, London, ON N6A 1A1, Canada", False),
        ("London, England", "10 Downing St, London SW1A 2AA, United Kingdom", True),
        ("Austin, TX", "Austin, TX", True),
    ],
)
def test_address_city_and_region_must_agree(location: str, address: str, expected: bool) -> None:
    place = GoogleMapsPlace(place_id="x", name="Northwind Bakery", address=address)
    assert _listing_matches("Northwind Bakery", location, None, place) is expected


def test_matching_website_does_not_override_a_conflicting_state() -> None:
    boston = GoogleMapsPlace(
        place_id="x",
        name="Acme",
        address="1 Tremont St, Boston, MA 02108",
        website="https://acme.com/",
    )
    assert _listing_matches("Acme", "Austin, TX", "acme.com", boston) is False


def test_matching_website_confirms_a_neighbouring_town_in_the_same_state() -> None:
    round_rock = GoogleMapsPlace(
        place_id="x", name="Acme", address="1 Main St, Round Rock, TX 78664", website="acme.com"
    )
    assert _listing_matches("Acme", "Austin, TX", "https://www.acme.com", round_rock) is True
    assert _listing_matches("Acme", "Austin, TX", None, round_rock) is False


@pytest.mark.parametrize(
    "client_site, listing_site, expected",
    [
        ("facebook.com/acmeAustin", "https://www.facebook.com/acmeBoston", False),
        ("https://facebook.com/AcmeAustin/", "https://m.facebook.com/acmeaustin?ref=x", True),
        ("facebook.com", "facebook.com/acmeaustin", False),
        ("acme.wixsite.com/home", "other.wixsite.com", False),
        ("acme.wixsite.com", "https://acme.wixsite.com/menu", True),
        ("acme.com", "shop.acme.com", True),
    ],
)
def test_shared_hosts_need_the_same_page(
    client_site: str, listing_site: str, expected: bool
) -> None:
    assert _websites_match(client_site, listing_site) is expected


def test_failed_review_fetch_is_reported_as_unavailable() -> None:
    tool = BusinessReportTool(project_id="test_bug_359_review_error")
    search = Mock()
    search.search.return_value = Mock(results=[])
    maps = Mock()
    maps.search_local_businesses.return_value = [NORTHWIND_BAKERY]
    maps.get_place_reviews.side_effect = RuntimeError("timeout")
    with (
        patch("src.research.business_report.get_search_client", return_value=search),
        patch("src.research.business_report.get_google_maps_client", return_value=maps),
        patch.object(BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)),
    ):
        result = tool.execute({"company_name": "Northwind Bakery", "location": "Austin, TX"})
    data = result.metadata["data"]
    assert maps.get_place_reviews.call_args.kwargs["raise_errors"] is True
    assert "could not be retrieved" in data["review_source"]
    assert data["confidence_level"] == "Low"


def test_listing_count_above_zero_with_no_review_text_is_unavailable_not_none() -> None:
    result, _, _ = _run("Northwind Bakery", "Austin, TX", [NORTHWIND_BAKERY], reviews=[])
    assert "could not be retrieved" in result.metadata["data"]["review_source"]


def test_listing_with_zero_reviews_says_it_has_none() -> None:
    zero = dataclasses.replace(NORTHWIND_BAKERY, reviews_count=0)
    result, _, _ = _run("Northwind Bakery", "Austin, TX", [zero], reviews=[])
    assert result.metadata["data"]["review_source"].endswith("has no reviews.")


def test_search_is_asked_to_raise_instead_of_returning_empty() -> None:
    _, maps, _ = _run("Northwind Bakery", "Austin, TX", [NORTHWIND_BAKERY])
    assert maps.search_local_businesses.call_args.kwargs["raise_errors"] is True


def test_website_survives_router_validation_and_input_preparation() -> None:
    """Codex review: BusinessReportInput had no `website`, so the API dropped it."""
    from backend.routers.research import validate_research_params
    from backend.services.research_service import research_service

    params = validate_research_params(
        "business_report",
        {
            "company_name": "Northwind Bakery",
            "location": "Austin, TX",
            "website": " northwindbakery.com ",
        },
    )
    assert params["website"] == "northwindbakery.com"

    client = Mock(name="client", location="Austin, TX", business_description="", ideal_customer="")
    client.name = "Northwind Bakery"
    project = Mock(platforms=["linkedin"])
    inputs = research_service._prepare_inputs(
        project=project, client=client, tool_name="business_report", params=params
    )
    assert inputs["website"] == "northwindbakery.com"

    tool = BusinessReportTool(project_id="test_bug_359_api_website")
    with patch.object(tool, "_search_google_maps", return_value={"reviews": []}) as maps:
        with (
            patch.object(tool, "_search_web", return_value=[]),
            patch.object(
                BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)
            ),
        ):
            tool.execute(inputs)
    assert maps.call_args.kwargs["website"] == "northwindbakery.com"


def test_address_with_no_words_gives_no_location_evidence() -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address=" , ,", website="acme.com")
    assert _listing_matches("Acme", "Austin, TX", "acme.com", place) is True
    assert _listing_matches("Acme", "Austin, TX", None, place) is False


class TestMapsClientRaiseErrors:
    """The client keeps returning empty results by default; raise_errors makes failures visible."""

    def test_missing_key(self) -> None:
        from src.utils.google_maps_search import GoogleMapsClient

        client = GoogleMapsClient(api_key="")
        client.api_key = None
        assert client.search_local_businesses("q", "Austin") == []
        assert client.get_place_reviews("pid").reviews == []
        with pytest.raises(RuntimeError, match="SerpAPI key"):
            client.search_local_businesses("q", "Austin", raise_errors=True)
        with pytest.raises(RuntimeError, match="SerpAPI key"):
            client.get_place_reviews("pid", raise_errors=True)

    def test_request_failure(self) -> None:
        from src.utils.google_maps_search import GoogleMapsClient

        client = GoogleMapsClient(api_key="test-key")
        with patch("requests.get", side_effect=ConnectionError("down")):
            assert client.search_local_businesses("q", "Austin") == []
            assert client.get_place_reviews("pid").reviews == []
            with pytest.raises(RuntimeError, match="search failed"):
                client.search_local_businesses("q", "Austin", raise_errors=True)
            with pytest.raises(RuntimeError, match="fetch reviews"):
                client.get_place_reviews("pid", raise_errors=True)


# ── Codex adversarial review, round 2 (7eefadd1) ─────────────────────────────


def test_listing_confirmed_by_the_clients_website_beats_an_exact_name() -> None:
    own = GoogleMapsPlace(
        place_id="ChIJ-own", name="Acme Bakery", address="1 Oak St, Austin, TX", website="acme.com"
    )
    other = GoogleMapsPlace(
        place_id="ChIJ-other", name="Acme", address="9 Elm St, Austin, TX", website="different.com"
    )
    for order in ([own, other], [other, own]):
        _, maps, _ = _run("Acme", "Austin, TX", order, website="https://acme.com")
        assert maps.get_place_reviews.call_args.args[0] == "ChIJ-own"


@pytest.mark.parametrize(
    "client_site, listing_site, expected",
    [
        ("linkedin.com/company/acme", "https://www.linkedin.com/company/acme-other/", False),
        ("linkedin.com/company/acme", "linkedin.com/company/acme/about", True),
        ("linkedin.com/company/", "linkedin.com/company/", False),
        ("yelp.com/biz/acme-austin", "yelp.com/biz/acme-boston", False),
        ("facebook.com/profile.php?id=1001", "facebook.com/profile.php?id=1002", False),
        ("facebook.com/profile.php?id=1001", "facebook.com/profile.php?id=1001&ref=x", True),
        ("https://www.google.com/maps/place/Acme", "https://www.google.com/maps/place/Acme", False),
        ("youtube.com/@acme", "youtube.com/@acme", True),
    ],
)
def test_shared_platform_pages_are_identified_by_their_own_id(
    client_site: str, listing_site: str, expected: bool
) -> None:
    assert _websites_match(client_site, listing_site) is expected


def test_same_named_listing_on_another_linkedin_page_is_not_used() -> None:
    other = GoogleMapsPlace(
        place_id="ChIJ-other", name="Acme", address="", website="linkedin.com/company/acme-other"
    )
    result, maps, _ = _run("Acme", "Austin, TX", [other], website="linkedin.com/company/acme")
    maps.get_place_reviews.assert_not_called()
    assert result.metadata["data"]["confidence_level"] == "Low"


@pytest.mark.parametrize(
    "location, address, expected",
    [
        ("Portland, ME", "1 Main St, Portland OR 97201", False),
        ("Portland, OR", "1 Main St, Portland OR 97201", True),
        ("Portland, Oregon", "1 Main St, Portland Oregon 97201", True),
        ("Portland, USA", "1 Main St, Portland OR 97201", True),
        ("London, UK", "10 Downing St, London SW1A 2AA", True),
    ],
)
def test_state_in_the_same_part_as_the_city_must_agree(
    location: str, address: str, expected: bool
) -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address=address)
    assert _listing_matches("Acme", location, None, place) is expected


def test_city_only_location_lets_the_clients_website_confirm_a_neighbouring_listing() -> None:
    cambridge = GoogleMapsPlace(
        place_id="ChIJ-cambridge",
        name="Acme",
        address="1 Main St, Cambridge, MA 02139",
        website="https://acme.com/",
    )
    _, maps, _ = _run("Acme", "Boston", [cambridge], website="acme.com")
    assert maps.get_place_reviews.call_args.args[0] == "ChIJ-cambridge"
    assert _listing_matches("Acme", "Boston", None, cambridge) is False


def test_unknown_review_count_with_no_rows_is_unavailable_not_zero() -> None:
    unknown = dataclasses.replace(NORTHWIND_BAKERY, reviews_count=None)
    result, _, _ = _run("Northwind Bakery", "Austin, TX", [unknown], reviews=[])
    source = result.metadata["data"]["review_source"]
    assert "could not be retrieved" in source
    assert "has no reviews" not in source


def test_review_response_count_fills_in_a_missing_search_count() -> None:
    unknown = dataclasses.replace(NORTHWIND_BAKERY, reviews_count=None)
    tool = BusinessReportTool(project_id="test_bug_359_counts")
    search = Mock()
    search.search.return_value = Mock(results=[])
    maps = Mock()
    maps.search_local_businesses.return_value = [unknown]
    maps.get_place_reviews.return_value = PlaceWithReviews(
        place=dataclasses.replace(unknown, reviews_count=12), reviews=[], total_reviews=12
    )
    with (
        patch("src.research.business_report.get_search_client", return_value=search),
        patch("src.research.business_report.get_google_maps_client", return_value=maps),
        patch.object(BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)),
    ):
        result = tool.execute({"company_name": "Northwind Bakery", "location": "Austin, TX"})
    data = result.metadata["data"]
    assert data["total_reviews"] == 12
    assert "could not be retrieved" in data["review_source"]


def test_listing_source_without_review_text_is_never_presented_as_reviews() -> None:
    tool = BusinessReportTool(project_id="test_bug_359_direct")
    with patch.object(
        BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)
    ) as claude:
        report = tool._synthesize_report(
            "Acme",
            "Austin, TX",
            [],
            {"reviews": [], "review_source": "Google Maps listing: Acme, 1 Oak St"},
        )
    assert report.confidence_level == "Low"
    assert report.review_source is not None
    assert report.review_source.startswith("No reviews were used")
    assert "Do not attribute" in claude.call_args.kwargs["prompt"]


# ── Codex adversarial review, round 3 (6c929ec7) ─────────────────────────────


def test_exact_local_listing_beats_another_branch_on_the_same_corporate_domain() -> None:
    boston = GoogleMapsPlace(place_id="ChIJ-boston", name="Acme", address="1 Main St, Boston, MA")
    dallas = GoogleMapsPlace(
        place_id="ChIJ-dallas",
        name="Acme",
        address="9 Elm St, Dallas, TX",
        website="https://acme.com/locations/dallas",
    )
    for order in ([boston, dallas], [dallas, boston]):
        _, maps, _ = _run("Acme", "Boston", order, website="https://acme.com/locations/boston")
        assert maps.get_place_reviews.call_args.args[0] == "ChIJ-boston"


@pytest.mark.parametrize(
    "client_site, listing_site, expected",
    [
        ("linkedin.com/in/acme", "linkedin.com/company/acme", False),
        ("linkedin.com/company/acme", "linkedin.com/company/acme/about/", True),
        ("https://www.ubereats.com/us/store/acme", "ubereats.com/store/acme", True),
    ],
)
def test_platform_account_namespace_is_kept(
    client_site: str, listing_site: str, expected: bool
) -> None:
    assert _websites_match(client_site, listing_site) is expected


@pytest.mark.parametrize("location", ["Portland, ME", "Portland ME", "Portland Maine"])
def test_typed_state_rejects_an_oregon_listing_with_or_without_a_comma(location: str) -> None:
    oregon = GoogleMapsPlace(
        place_id="ChIJ-oregon",
        name="Acme",
        address="1 Main St, Portland, OR",
        website="https://acme.com",
    )
    result, maps, _ = _run("Acme", location, [oregon], website="acme.com")
    maps.get_place_reviews.assert_not_called()
    assert result.metadata["data"]["confidence_level"] == "Low"


def test_comma_free_city_and_state_still_match_their_own_listing() -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address="1 Main St, Portland, ME 04101")
    assert _listing_matches("Acme", "Portland ME", None, place) is True
    assert _listing_matches("Acme", "Kansas City", None, place) is False


def test_positive_fetch_count_overrides_a_stale_zero_and_covers_the_rows() -> None:
    stale = dataclasses.replace(NORTHWIND_BAKERY, reviews_count=0)
    tool = BusinessReportTool(project_id="test_bug_359_stale_zero")
    search = Mock()
    search.search.return_value = Mock(results=[])
    maps = Mock()
    maps.search_local_businesses.return_value = [stale]
    rows = [UPPER_CRUST_REVIEW, UPPER_CRUST_REVIEW]
    maps.get_place_reviews.return_value = PlaceWithReviews(
        place=dataclasses.replace(stale, reviews_count=12), reviews=rows, total_reviews=12
    )
    with (
        patch("src.research.business_report.get_search_client", return_value=search),
        patch("src.research.business_report.get_google_maps_client", return_value=maps),
        patch.object(BusinessReportTool, "_call_claude_api", return_value=dict(CONFIDENT_ANALYSIS)),
    ):
        result = tool.execute({"company_name": "Northwind Bakery", "location": "Austin, TX"})
    data = result.metadata["data"]
    assert data["total_reviews"] == 12
    assert data["reviews_analyzed"] == 2


def test_unknown_provider_total_stays_unknown_even_with_rows() -> None:
    """Codex round 4: the rows are a capped sample, not the business's total."""
    unknown = dataclasses.replace(NORTHWIND_BAKERY, reviews_count=None)
    result, _, _ = _run("Northwind Bakery", "Austin, TX", [unknown])
    data = result.metadata["data"]
    assert data["total_reviews"] is None
    assert data["reviews_analyzed"] == 1


# ── Codex adversarial review, round 4 (8f9f6bb1) ─────────────────────────────


def test_exact_name_on_the_clients_site_beats_a_local_lookalike_with_another_site() -> None:
    own = GoogleMapsPlace(
        place_id="ChIJ-own", name="Northwind", address="", website="northwind.com"
    )
    dental = GoogleMapsPlace(
        place_id="ChIJ-dental",
        name="Northwind Dental",
        address="1 Oak St, Austin, TX",
        website="northwinddental.com",
    )
    for order in ([own, dental], [dental, own]):
        _, maps, _ = _run("Northwind", "Austin, TX", order, website="https://northwind.com")
        assert maps.get_place_reviews.call_args.args[0] == "ChIJ-own"


@pytest.mark.parametrize(
    "address, expected",
    [
        ("1 Main St, Port Washington, NY 11050", True),
        ("1 Main St, Port Townsend, WA 98368", False),
    ],
)
def test_state_name_inside_a_city_name_is_not_split_off(address: str, expected: bool) -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address=address)
    assert _listing_matches("Acme", "Port Washington", None, place) is expected


@pytest.mark.parametrize("location", ["Portland ME 04101", "Portland, ME 04101"])
def test_trailing_postcode_does_not_hide_the_typed_state(location: str) -> None:
    oregon = GoogleMapsPlace(
        place_id="ChIJ-oregon",
        name="Acme",
        address="9 Elm St, Portland, OR 97201",
        website="https://acme.com",
    )
    _, maps, _ = _run("Acme", location, [oregon], website="acme.com")
    maps.get_place_reviews.assert_not_called()
    maine = GoogleMapsPlace(place_id="x", name="Acme", address="1 Main St, Portland, ME 04102")
    assert _listing_matches("Acme", location, None, maine) is True


def test_comma_free_location_with_a_postcode_spans_address_parts() -> None:
    assert _listing_matches("Upper Crust Bakery", "Austin TX 78756", None, UPPER_CRUST) is True


# ── Codex adversarial review, round 5 (3dccfda3) ─────────────────────────────


def test_requested_city_beats_a_same_state_neighbour_on_the_clients_site() -> None:
    boston = GoogleMapsPlace(place_id="ChIJ-boston", name="Acme", address="1 Main St, Boston, MA")
    cambridge = GoogleMapsPlace(
        place_id="ChIJ-cambridge",
        name="Acme",
        address="2 Main St, Cambridge, MA",
        website="https://acme.com",
    )
    for order in ([boston, cambridge], [cambridge, boston]):
        _, maps, _ = _run("Acme", "Boston, MA", order, website="acme.com")
        assert maps.get_place_reviews.call_args.args[0] == "ChIJ-boston"
    _, maps, _ = _run("Acme", "Boston, MA", [cambridge], website="acme.com")
    assert maps.get_place_reviews.call_args.args[0] == "ChIJ-cambridge"


@pytest.mark.parametrize(
    "location, address, expected",
    [
        ("London, SW1A 2AA, UK", "10 Downing St, London SW1A 2AA, United Kingdom", True),
        ("London, SW1A 2AA, UK", "1 Dundas St, London, ON N6A 1A1, Canada", False),
        ("District 1, Ho Chi Minh City", "5 Le Loi, District 1, Ho Chi Minh City", True),
        ("District 1, Ho Chi Minh City", "5 Le Loi, District 3, Ho Chi Minh City", False),
        ("Sydney, Australia", "1 George St, Sydney NSW 2000, Australia", True),
        ("Sydney, NSW", "1 George St, Sydney NSW 2000, Australia", True),
        ("Sydney, Australia", "1 Main St, Sydney, NS B1P 1A1, Canada", False),
    ],
)
def test_round5_location_parsing(location: str, address: str, expected: bool) -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address=address)
    assert _listing_matches("Acme", location, None, place) is expected


# ── Codex adversarial review, round 6 (7435ac17) ─────────────────────────────


@pytest.mark.parametrize(
    "address, expected",
    [
        ("1 Main St, Newcastle WA 98059, USA", False),
        ("1 Hunter St, Newcastle NSW 2300, Australia", True),
    ],
)
def test_explicit_country_beats_an_ambiguous_state_abbreviation(
    address: str, expected: bool
) -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address=address)
    assert _listing_matches("Acme", "Newcastle, Australia", None, place) is expected


def test_clients_site_in_a_neighbour_town_beats_a_local_listing_on_another_site() -> None:
    cambridge = GoogleMapsPlace(
        place_id="ChIJ-cambridge",
        name="Acme",
        address="2 Main St, Cambridge, MA",
        website="acme.com",
    )
    boston_other = GoogleMapsPlace(
        place_id="ChIJ-boston-other",
        name="Acme",
        address="1 Main St, Boston, MA",
        website="https://other-acme.com",
    )
    for order in ([cambridge, boston_other], [boston_other, cambridge]):
        _, maps, _ = _run("Acme", "Boston, MA", order, website="acme.com")
        assert maps.get_place_reviews.call_args.args[0] == "ChIJ-cambridge"


@pytest.mark.parametrize(
    "location, address, expected",
    [
        ("London SW1A 2AA, UK", "10 Downing St, London, United Kingdom", True),
        ("London SW1A 2AA, UK", "1 Dundas St, London, ON N6A 1A1, Canada", False),
        ("District 1, Ho Chi Minh City", "5 Le Loi, District 3, Ho Chi Minh City", False),
    ],
)
def test_postcode_typed_after_the_city(location: str, address: str, expected: bool) -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address=address)
    assert _listing_matches("Acme", location, None, place) is expected
