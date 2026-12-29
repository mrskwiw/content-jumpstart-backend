"""Bug #359: ranking Google Maps candidates for an operator to confirm.

The Business Report used to take the first Maps hit for "<name> near <location>",
so "QA1227 Northwind Bakery" (Austin) got Upper Crust Bakery's ~1,530 reviews. The
report now reads reviews only from the listing an operator confirmed for the client
(see test_business_report_confirmed_listing.py). The matcher tested here only
orders the candidates the operator is shown and marks the likely one ``suggested``;
it never decides whose reviews are used.

The location and name cases below come from six rounds of Codex adversarial review
of the earlier matcher; they still decide what is suggested.
"""

import dataclasses
from typing import List, Optional
from unittest.mock import Mock, patch

import pytest

from src.research.business_report import (
    _listing_matches,
    _names_match,
    _websites_match,
    find_listing_candidates,
)
from src.utils.google_maps_search import GoogleMapsPlace

UPPER_CRUST = GoogleMapsPlace(
    place_id="ChIJ-upper-crust",
    name="Upper Crust Bakery",
    address="4508 Burnet Rd, Austin, TX 78756",
    rating=4.7,
    reviews_count=1530,
    website="https://www.uppercrustbakery.com/",
)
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


def _candidates(
    company_name: str,
    location: str,
    places: List[GoogleMapsPlace],
    website: Optional[str] = None,
) -> tuple[list, Mock]:
    maps = Mock()
    maps.search_local_businesses.return_value = places
    with patch("src.research.business_report.get_google_maps_client", return_value=maps):
        return find_listing_candidates(company_name, location, website=website), maps


def _suggested(
    company_name: str,
    location: str,
    places: List[GoogleMapsPlace],
    website: Optional[str] = None,
) -> Optional[str]:
    """The place id an operator would see pre-selected, or None for no suggestion."""
    found, _ = _candidates(company_name, location, places, website)
    return next((c["place_id"] for c in found if c["suggested"]), None)


# ── What the operator is shown ───────────────────────────────────────────────


def test_qa1227_northwind_bakery_gets_no_suggestion_from_upper_crust() -> None:
    found, maps = _candidates("QA1227 Northwind Bakery", "Austin, TX", [UPPER_CRUST])
    assert [c["place_id"] for c in found] == ["ChIJ-upper-crust"]
    assert found[0]["suggested"] is False
    assert maps.search_local_businesses.call_args.kwargs["raise_errors"] is True
    maps.get_place_reviews.assert_not_called()


def test_candidates_carry_what_the_operator_needs_to_choose() -> None:
    found, _ = _candidates("Upper Crust Bakery", "Austin, TX", [UPPER_CRUST])
    assert found == [
        {
            "place_id": "ChIJ-upper-crust",
            "name": "Upper Crust Bakery",
            "address": "4508 Burnet Rd, Austin, TX 78756",
            "website": "https://www.uppercrustbakery.com/",
            "rating": 4.7,
            "reviews_count": 1530,
            "category": None,
            "suggested": True,
        }
    ]


def test_listings_without_a_place_id_are_not_offered() -> None:
    no_id = dataclasses.replace(NORTHWIND_BAKERY, place_id="")
    found, _ = _candidates("Northwind Bakery", "Austin, TX", [no_id, UPPER_CRUST])
    assert [c["place_id"] for c in found] == ["ChIJ-upper-crust"]


def test_best_match_comes_first_and_the_rest_keep_maps_order() -> None:
    found, _ = _candidates(
        "Northwind Bakery", "Austin, TX", [UPPER_CRUST, NORTHWIND_DENTAL, NORTHWIND_BAKERY]
    )
    assert [c["place_id"] for c in found] == [
        "ChIJ-northwind-bakery",
        "ChIJ-upper-crust",
        "ChIJ-northwind-dental",
    ]
    assert [c["suggested"] for c in found] == [True, False, False]


def test_search_failure_propagates_for_the_router_to_report() -> None:
    maps = Mock()
    maps.search_local_businesses.side_effect = RuntimeError("Google Maps search failed: down")
    with patch("src.research.business_report.get_google_maps_client", return_value=maps):
        with pytest.raises(RuntimeError, match="search failed"):
            find_listing_candidates("Acme", "Austin, TX")


def test_no_results_gives_an_empty_list() -> None:
    found, _ = _candidates("Acme", "Austin, TX", [])
    assert found == []


# ── Which candidate is suggested (Codex review rounds 1–6) ───────────────────


def test_same_city_lookalike_listed_first_loses_to_the_clients_own_listing() -> None:
    assert (
        _suggested("Northwind Bakery", "Austin, TX", [NORTHWIND_DENTAL, NORTHWIND_BAKERY])
        == "ChIJ-northwind-bakery"
    )


def test_same_city_lookalike_alone_is_not_suggested() -> None:
    assert _suggested("Northwind Bakery", "Austin, TX", [NORTHWIND_DENTAL]) is None


def test_same_name_in_another_city_is_not_suggested() -> None:
    elsewhere = dataclasses.replace(UPPER_CRUST, address="12 Elm St, Dallas, TX 75201")
    assert _suggested("Upper Crust Bakery", "Austin, TX", [elsewhere]) is None


def test_exact_name_outranks_a_contained_name() -> None:
    longer = GoogleMapsPlace(
        place_id="ChIJ-longer", name="Northwind Bakery Outlet", address="1 Oak St, Austin, TX"
    )
    assert (
        _suggested("Northwind Bakery", "Austin, TX", [longer, NORTHWIND_BAKERY])
        == "ChIJ-northwind-bakery"
    )


def test_name_and_website_are_enough_without_an_address() -> None:
    moved = dataclasses.replace(UPPER_CRUST, address="")
    assert (
        _suggested("Upper Crust Bakery", "Austin, TX", [moved], "www.uppercrustbakery.com")
        == "ChIJ-upper-crust"
    )


def test_listing_on_the_clients_website_beats_an_exact_name_on_another_site() -> None:
    own = GoogleMapsPlace(
        place_id="ChIJ-own", name="Acme Bakery", address="1 Oak St, Austin, TX", website="acme.com"
    )
    other = GoogleMapsPlace(
        place_id="ChIJ-other", name="Acme", address="9 Elm St, Austin, TX", website="different.com"
    )
    for order in ([own, other], [other, own]):
        assert _suggested("Acme", "Austin, TX", order, "https://acme.com") == "ChIJ-own"


def test_same_named_listing_on_another_linkedin_page_is_not_suggested() -> None:
    other = GoogleMapsPlace(
        place_id="ChIJ-other", name="Acme", address="", website="linkedin.com/company/acme-other"
    )
    assert _suggested("Acme", "Austin, TX", [other], "linkedin.com/company/acme") is None


def test_city_only_location_lets_the_clients_website_suggest_a_neighbouring_listing() -> None:
    cambridge = GoogleMapsPlace(
        place_id="ChIJ-cambridge",
        name="Acme",
        address="1 Main St, Cambridge, MA 02139",
        website="https://acme.com/",
    )
    assert _suggested("Acme", "Boston", [cambridge], "acme.com") == "ChIJ-cambridge"
    assert _suggested("Acme", "Boston", [cambridge]) is None


def test_exact_local_listing_beats_another_branch_on_the_same_corporate_domain() -> None:
    boston = GoogleMapsPlace(place_id="ChIJ-boston", name="Acme", address="1 Main St, Boston, MA")
    dallas = GoogleMapsPlace(
        place_id="ChIJ-dallas",
        name="Acme",
        address="9 Elm St, Dallas, TX",
        website="https://acme.com/locations/dallas",
    )
    for order in ([boston, dallas], [dallas, boston]):
        assert (
            _suggested("Acme", "Boston", order, "https://acme.com/locations/boston")
            == "ChIJ-boston"
        )


@pytest.mark.parametrize("location", ["Portland, ME", "Portland ME", "Portland Maine"])
def test_typed_state_rejects_an_oregon_listing_with_or_without_a_comma(location: str) -> None:
    oregon = GoogleMapsPlace(
        place_id="ChIJ-oregon",
        name="Acme",
        address="1 Main St, Portland, OR",
        website="https://acme.com",
    )
    assert _suggested("Acme", location, [oregon], "acme.com") is None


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
        assert _suggested("Northwind", "Austin, TX", order, "https://northwind.com") == "ChIJ-own"


@pytest.mark.parametrize("location", ["Portland ME 04101", "Portland, ME 04101"])
def test_trailing_postcode_does_not_hide_the_typed_state(location: str) -> None:
    oregon = GoogleMapsPlace(
        place_id="ChIJ-oregon",
        name="Acme",
        address="9 Elm St, Portland, OR 97201",
        website="https://acme.com",
    )
    assert _suggested("Acme", location, [oregon], "acme.com") is None
    maine = GoogleMapsPlace(place_id="x", name="Acme", address="1 Main St, Portland, ME 04102")
    assert _listing_matches("Acme", location, None, maine) is True


def test_requested_city_beats_a_same_state_neighbour_on_the_clients_site() -> None:
    boston = GoogleMapsPlace(place_id="ChIJ-boston", name="Acme", address="1 Main St, Boston, MA")
    cambridge = GoogleMapsPlace(
        place_id="ChIJ-cambridge",
        name="Acme",
        address="2 Main St, Cambridge, MA",
        website="https://acme.com",
    )
    for order in ([boston, cambridge], [cambridge, boston]):
        assert _suggested("Acme", "Boston, MA", order, "acme.com") == "ChIJ-boston"
    assert _suggested("Acme", "Boston, MA", [cambridge], "acme.com") == "ChIJ-cambridge"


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
        assert _suggested("Acme", "Boston, MA", order, "acme.com") == "ChIJ-cambridge"


# ── The matcher itself ───────────────────────────────────────────────────────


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


def test_location_without_a_city_word_never_matches_by_address() -> None:
    place = GoogleMapsPlace(place_id="x", name="Northwind Bakery", address="Austin, TX")
    assert _listing_matches("Northwind Bakery", ", TX", None, place) is False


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


def test_address_with_no_words_gives_no_location_evidence() -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address=" , ,", website="acme.com")
    assert _listing_matches("Acme", "Austin, TX", "acme.com", place) is True
    assert _listing_matches("Acme", "Austin, TX", None, place) is False


@pytest.mark.parametrize("call", ["search", "reviews"])
def test_a_provider_error_never_puts_the_serpapi_key_in_logs_or_errors(call: str) -> None:
    """A 429 from SerpAPI carries the request URL, and the URL carries the key."""
    import requests

    from src.utils.google_maps_search import GoogleMapsClient

    sentinel = "SENTINEL-KEY-359"  # pragma: allowlist secret
    failed = requests.Response()
    failed.status_code = 429
    error = requests.HTTPError(
        f"429 Client Error: Too Many Requests for url: "
        f"https://serpapi.com/search?engine=google_maps&api_key={sentinel}",
        response=failed,
    )
    reply = Mock()
    reply.raise_for_status.side_effect = error
    client = GoogleMapsClient(api_key=sentinel)
    with (
        patch("requests.get", return_value=reply),
        patch("src.utils.google_maps_search.logger") as log,
    ):
        with pytest.raises(RuntimeError) as raised:
            if call == "search":
                client.search_local_businesses("q", "Austin", raise_errors=True)
            else:
                client.get_place_reviews("pid", raise_errors=True)
    assert "HTTP 429" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    logged = repr(log.mock_calls)
    assert sentinel not in str(raised.value)
    assert sentinel not in logged
    assert "exc_info" not in logged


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


def test_comma_free_city_and_state_still_match_their_own_listing() -> None:
    place = GoogleMapsPlace(place_id="x", name="Acme", address="1 Main St, Portland, ME 04101")
    assert _listing_matches("Acme", "Portland ME", None, place) is True
    assert _listing_matches("Acme", "Kansas City", None, place) is False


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


def test_comma_free_location_with_a_postcode_spans_address_parts() -> None:
    assert _listing_matches("Upper Crust Bakery", "Austin TX 78756", None, UPPER_CRUST) is True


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
