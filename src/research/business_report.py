"""Business Report Tool - Research Add-On

Analyzes company perception, strengths, pain points, and value proposition
using web searches and Google Maps reviews with AI-powered synthesis.

Price: 50 credits (~$100-125, replaces 3-4 hours of market research)
"""

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..models.business_report_models import (
    BusinessReportOutput,
    get_analysis_date,
)
from ..utils.logger import logger
from ..utils.web_search import get_search_client
from ..utils.google_maps_search import get_google_maps_client
from .base import ResearchTool
from .validation_mixin import CommonValidationMixin


def _star_count(rating: Any) -> int:
    """Convert a review rating of any type into a star count.

    Google Maps ratings arrive as floats (4.5), strings, or missing.

    Args:
        rating: Raw rating value from the review payload.

    Returns:
        ``int(round(float(rating)))`` clamped to 0..5; 0 for None or unparsable values.
    """
    try:
        value = int(round(float(rating)))
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, min(5, value))


# ── Bug #359: reviews come only from the client's confirmed Google listing ──────
#
# A Google Maps search returns whatever ranks first for "<name> near <location>".
# For a business with no listing that is a different business in the same city
# (QA1227 Northwind Bakery got Upper Crust Bakery's ~1,530 reviews). So the report
# never picks a listing: an operator confirms the client's own place id, or that it
# has none, and the report reads reviews from that place id only.
#
# The matcher below only RANKS the candidates the operator is shown and marks the
# likely one (find_listing_candidates). A listing looks like the client's when its
# name matches AND its address is in the client's city or its website is the
# client's own, and the client's stated state/country never conflicts with it.

# Words that describe what a business is or its legal form, not which business it
# is. "Northwind Bakery" and "Upper Crust Bakery" share "bakery" but are different
# businesses, so matching ignores these when the names have other words.
_GENERIC_NAME_WORDS = frozenset(
    {
        "the",
        "and",
        "of",
        "co",
        "company",
        "inc",
        "incorporated",
        "llc",
        "ltd",
        "limited",
        "corp",
        "corporation",
        "group",
        "pllc",
        "pc",
        "bakery",
        "bakeshop",
        "cafe",
        "coffee",
        "roasters",
        "roastery",
        "restaurant",
        "shop",
        "store",
        "studio",
        "salon",
        "clinic",
        "dental",
        "dentistry",
        "family",
        "practice",
        "agency",
        "services",
        "service",
    }
)
_LEGAL_SUFFIXES = frozenset({"co", "inc", "incorporated", "llc", "ltd", "limited", "corp", "pllc"})

# Words that say what kind of business it is, folded so that two spellings of the
# same kind compare equal ("Joe's Cafe" = "Joe's Coffee").
_NAME_SYNONYMS = {
    "café": "coffee",
    "cafe": "coffee",
    "coffeehouse": "coffee",
    "coffeeshop": "coffee",
    "roasters": "coffee",
    "roastery": "coffee",
    "bakeshop": "bakery",
    "bakehouse": "bakery",
    "dentistry": "dental",
    "dentist": "dental",
    "dentists": "dental",
    "centre": "center",
    "services": "service",
}

# Words that never tell two businesses apart: articles and legal forms.
_NAME_FILLER = frozenset({"the", "and", "of", "a", "company", "group"} | _LEGAL_SUFFIXES)

# Hosts many businesses share: the page (first path segment) identifies the business.
_SHARED_HOSTS = frozenset(
    {
        "facebook.com",
        "fb.com",
        "instagram.com",
        "linkedin.com",
        "x.com",
        "twitter.com",
        "tiktok.com",
        "youtube.com",
        "pinterest.com",
        "yelp.com",
        "linktr.ee",
        "sites.google.com",
        "google.com",
        "maps.google.com",
        "goo.gl",
        "maps.app.goo.gl",
        "g.page",
        "business.google.com",
        "etsy.com",
        "nextdoor.com",
        "tripadvisor.com",
        "doordash.com",
        "ubereats.com",
        "grubhub.com",
        "toasttab.com",
        "square.site",
        "booksy.com",
        "vagaro.com",
        "zocdoc.com",
    }
)

# Path words on shared platforms that are routes, not a business's identifier.
_PLATFORM_ROUTE_WORDS = frozenset(
    {
        "company", "school", "showcase", "in", "pub", "pages", "pg", "people", "biz",
        "store", "stores", "shop", "restaurant", "restaurants", "menu", "c", "user",
        "channel", "view", "site", "s", "u", "business",
        "businesses", "profile", "profiles", "p", "book", "provider", "doctor",
    }
)  # fmt: skip
# Locale prefixes that some platforms put before the route ("us/store/acme").
_PLATFORM_LOCALE_WORDS = frozenset({"us", "en", "en-us", "en-gb", "gb", "ca", "en-ca"})
# Routes that never identify one business (search and map pages).
_PLATFORM_NO_ID_ROUTES = frozenset({"maps", "search", "place", "url", "share", "sharer"})

# Site builders that give each business a subdomain: only the same subdomain matches.
_SHARED_SUBDOMAIN_HOSTS = frozenset(
    {
        "wixsite.com",
        "business.site",
        "square.site",
        "squarespace.com",
        "weebly.com",
        "wordpress.com",
        "godaddysites.com",
        "myshopify.com",
        "carrd.co",
        "webflow.io",
        "github.io",
        "netlify.app",
        "vercel.app",
    }
)

_US_STATES = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar", "california": "ca",
    "colorado": "co", "connecticut": "ct", "delaware": "de", "florida": "fl", "georgia": "ga",
    "hawaii": "hi", "idaho": "id", "illinois": "il", "indiana": "in", "iowa": "ia",
    "kansas": "ks", "kentucky": "ky", "louisiana": "la", "maine": "me", "maryland": "md",
    "massachusetts": "ma", "michigan": "mi", "minnesota": "mn", "mississippi": "ms",
    "missouri": "mo", "montana": "mt", "nebraska": "ne", "nevada": "nv",
    "new hampshire": "nh", "new jersey": "nj", "new mexico": "nm", "new york": "ny",
    "north carolina": "nc", "north dakota": "nd", "ohio": "oh", "oklahoma": "ok",
    "oregon": "or", "pennsylvania": "pa", "rhode island": "ri", "south carolina": "sc",
    "south dakota": "sd", "tennessee": "tn", "texas": "tx", "utah": "ut", "vermont": "vt",
    "virginia": "va", "washington": "wa", "west virginia": "wv", "wisconsin": "wi",
    "wyoming": "wy", "district of columbia": "dc", "puerto rico": "pr",
}  # fmt: skip
_AU_STATES = {
    "new south wales": "nsw", "victoria": "vic", "queensland": "qld",
    "western australia": "wa", "south australia": "sa", "tasmania": "tas",
    "australian capital territory": "act", "northern territory": "nt",
}  # fmt: skip
_CA_PROVINCES = {
    "alberta": "ab", "british columbia": "bc", "manitoba": "mb", "new brunswick": "nb",
    "newfoundland and labrador": "nl", "nova scotia": "ns", "ontario": "on",
    "prince edward island": "pe", "quebec": "qc", "saskatchewan": "sk",
    "northwest territories": "nt", "nunavut": "nu", "yukon": "yt",
}  # fmt: skip

# Full region and country names folded to one short form, so "Texas" = "TX".
_REGION_ALIASES = {
    **_US_STATES,
    **_CA_PROVINCES,
    **_AU_STATES,
    "nsw": "nsw",
    "vic": "vic",
    "qld": "qld",
    "tas": "tas",
    "act": "act",
    "us": "us",
    "usa": "us",
    "united states": "us",
    "united states of america": "us",
    "uk": "uk",
    "gb": "uk",
    "united kingdom": "uk",
    "great britain": "uk",
    "england": "uk",
    "scotland": "uk",
    "wales": "uk",
    "northern ireland": "uk",
}

# Every short region form, to recognise a state written right after the city.
_KNOWN_REGIONS = frozenset(_REGION_ALIASES.values())

# Countries, in their folded short form.
_COUNTRIES = frozenset({"us", "uk", "canada", "australia"})

# A country is consistent with an address that names one of its states/provinces.
_COUNTRY_SUBREGIONS = {
    "us": frozenset(_US_STATES.values()),
    "canada": frozenset(_CA_PROVINCES.values()),
    "australia": frozenset(_AU_STATES.values()),
}

# How many Maps candidates an operator is shown. One search call returns them all.
_MAPS_CANDIDATES = 8

NO_LISTING_CONFIRMED = (
    "No reviews were used: no Google listing has been confirmed for this client. "
    "Confirm the client's listing in the Business Report setup or on the client "
    "profile to include its reviews."
)
LISTING_FOR_ANOTHER_SUBJECT = (
    "No reviews were used: reviews come only from a Google listing confirmed for the "
    "client profile's business name and location, and this report is on a different "
    "name or location. To include reviews: if this report's business is the right one, "
    "update the profile to it first; if the profile's Google listing isn't confirmed "
    "yet, confirm it (Business Report setup or client profile); then run the report "
    "with the profile's name and location."
)
NO_GOOGLE_LISTING = (
    "No reviews were used: the operator confirmed that this business has no Google listing."
)


def _tokens(text: str) -> List[str]:
    """Case-folded, accent-free word tokens with apostrophes dropped ("Joe's" -> "joes").

    Unicode-aware, so names in any script tokenize ("東京" -> ["東京"]).

    Args:
        text: Any free text (a business name or an address).

    Returns:
        The words of ``text``, in order.
    """
    decomposed = unicodedata.normalize("NFKD", text.replace("&", " and "))
    cleaned = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    cleaned = re.sub(r"['\u2019]", "", cleaned)
    return re.findall(r"[^\W_]+", cleaned)


def _name_match_strength(client_name: str, listing_name: str) -> int:
    """How strongly a listing's name names the client's business.

    After folding synonyms ("cafe" = "coffee") and dropping filler and legal words,
    one name's words must all appear in the other: "Northwind" matches "Northwind
    Bakery", but "Northwind Bakery" does not match "Northwind Dental" or "Northwind
    Plumbing", because each has a word the other lacks. The shared words must
    include a distinctive one; otherwise ("The Bakery") the names must be equal.

    Args:
        client_name: The client's business name.
        listing_name: The name on the Google Maps listing.

    Returns:
        2 for the same name, 1 for one name contained in the other, 0 for no match.
    """
    client_words = _name_words(client_name)
    listing_words = _name_words(listing_name)
    if not client_words or not listing_words:
        return 0
    if client_words == listing_words:
        return 2
    if not any(w not in _GENERIC_NAME_WORDS for w in client_words & listing_words):
        return 0
    return 1 if client_words <= listing_words or listing_words <= client_words else 0


def _name_words(name: str) -> frozenset:
    """The words of a business name that say which business it is, synonyms folded."""
    words = (_NAME_SYNONYMS.get(t, t) for t in _tokens(name))
    return frozenset(w for w in words if w not in _NAME_FILLER)


def _names_match(client_name: str, listing_name: str) -> bool:
    """Whether a listing's name names the client's business (see ``_name_match_strength``).

    Args:
        client_name: The client's business name.
        listing_name: The name on the Google Maps listing.

    Returns:
        True when the names refer to the same business.
    """
    return _name_match_strength(client_name, listing_name) > 0


def _site_key(url: Optional[str]) -> str:
    """What identifies a website: its host, plus the page on a shared platform.

    "https://www.Acme.com/x" -> "acme.com"; "facebook.com/AcmeAustin/" ->
    "facebook.com/acmeaustin", because every business on Facebook shares its host.

    Args:
        url: A URL, a bare domain, or None.

    Returns:
        The lower-case key; "" when there is no host.
    """
    if not url:
        return ""
    value = url.strip().lower()
    value = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value)
    host_part, _, path = value.partition("/")
    host = host_part.split("?", 1)[0].split("#", 1)[0].split(":", 1)[0]
    host = host[4:] if host.startswith("www.") else host
    if host.startswith("m."):
        host = host[2:]
    if host in _SHARED_HOSTS:
        page = _platform_page_id(path)
        return f"{host}/{page}" if page else ""
    return host


def _platform_page_id(path: str) -> str:
    """The business's own identifier in a shared-platform URL path, or "".

    The route stays part of the id, so "company/acme/about" -> "company/acme" and
    "in/acme" -> "in/acme" (LinkedIn), "biz/acme-austin" (Yelp), "@acme",
    "profile.php?id=42" -> "id=42". A path with no identifier ("company/",
    "maps/place/…") gives "": no website evidence.
    """
    route, _, query = path.partition("?")
    segments = [seg for seg in route.split("#", 1)[0].split("/") if seg]
    if segments and segments[0] in _PLATFORM_NO_ID_ROUTES:
        return ""
    if segments[:1] == ["profile.php"]:
        ident = next((q for q in query.split("&") if q.startswith("id=")), "")
        return ident if len(ident) > 3 else ""
    namespace: List[str] = []
    for seg in segments:
        if seg in _PLATFORM_LOCALE_WORDS and not namespace:
            continue
        if seg in _PLATFORM_ROUTE_WORDS:
            namespace.append(seg)
            continue
        # Keep the route ("company", "in") so a person and a company page with the
        # same slug stay different accounts.
        return "/".join(namespace + [seg])
    return ""


def _websites_match(client_website: Optional[str], listing_website: Optional[str]) -> bool:
    """Whether two websites are the same site.

    A subdomain of the client's own domain counts. On a shared platform
    (Facebook, a site builder, a booking site) the page must be the same too, and
    a subdomain of the platform (``acme.wixsite.com``) must be the same subdomain.

    Args:
        client_website: The client's website, if known.
        listing_website: The website on the listing, if any.

    Returns:
        True when both sites are present and identify the same business.
    """
    a, b = _site_key(client_website), _site_key(listing_website)
    if not a or not b:
        return False
    if a == b:
        return True
    if "/" in a or "/" in b:
        return False
    if _is_shared_subdomain(a) or _is_shared_subdomain(b):
        return False
    return a.endswith("." + b) or b.endswith("." + a)


def _is_shared_subdomain(host: str) -> bool:
    """Whether ``host`` is a business's subdomain on a shared site builder."""
    return any(host.endswith("." + shared) for shared in _SHARED_SUBDOMAIN_HOSTS)


def _region_tokens(region: str) -> List[str]:
    """A state, province or country, with common aliases folded ("Texas" -> ["tx"])."""
    return _normalize_region_words(_tokens(region))


def _normalize_region_words(segment: List[str]) -> List[str]:
    """Fold a leading full region name to its short form ("texas 78701" -> "tx 78701")."""
    for n in (4, 3, 2, 1):
        alias = _REGION_ALIASES.get(" ".join(segment[:n])) if len(segment) >= n else None
        if alias:
            return [alias] + segment[n:]
    return segment


def _split_trailing_region(words: List[str]) -> tuple[List[str], List[str]]:
    """Split "portland me" / "portland oregon" into city and a recognised region.

    Returns:
        (city words, region words); the region is empty when the location does not
        end in a recognised state, province or country, or nothing would be left
        for the city.
    """
    for n in (4, 3, 2, 1):
        tail = " ".join(words[-n:])
        if len(words) > n and (tail in _REGION_ALIASES or tail in _KNOWN_REGIONS):
            return words[:-n], words[-n:]
    return words, []


def _starts_with(segment: List[str], words: List[str]) -> bool:
    return bool(words) and segment[: len(words)] == words


def _is_postcode(word: str) -> bool:
    """A postcode-like word (it holds a digit): "04101", "sw1a", "2aa", "m5v"."""
    return any(ch.isdigit() for ch in word)


def _is_city_postcode(word: str) -> bool:
    """A postcode typed after a city name: "sw1a", "2aa", "04101" — but not the
    short locality number in "District 1"."""
    return _is_postcode(word) and len(word) >= 3


def _location_readings(location: str) -> List[tuple[List[str], List[str]]]:
    """The ways to read a client location as (city words, region words).

    "Austin, TX" -> one reading. A location typed without a comma has two: the
    whole text as the city ("Port Washington"), then a trailing recognised region
    split off ("Portland ME 04101" -> "portland" + "me"). Postcodes are dropped
    from the region so "ME 04101" agrees with "ME 04102".
    """
    parts = location.split(",")
    city = _tokens(parts[0])
    if len(parts) > 1:
        # The first later part that still has words once postcodes are dropped is
        # the region: "London, SW1A 2AA, UK" -> "uk". The city keeps its digits
        # ("District 1" is not "District 3").
        regions = ([w for w in _region_tokens(p) if not _is_postcode(w)] for p in parts[1:])
        region = next((r for r in regions if r), [])
        comma_readings = [(city, region)]
        # "London SW1A 2AA, UK": also read the city without a trailing postcode.
        bare = list(city)
        while len(bare) > 1 and _is_city_postcode(bare[-1]):
            bare.pop()
        if bare != city:
            comma_readings.append((bare, region))
        return comma_readings
    readings: List[tuple[List[str], List[str]]] = [(city, [])]
    without_postcode = list(city)
    while without_postcode and _is_postcode(without_postcode[-1]):
        without_postcode.pop()
    split_city, split_region = _split_trailing_region(without_postcode)
    if split_region:
        readings.append((split_city, _normalize_region_words(split_region)))
    return readings


def _location_evidence(location: str, address: Optional[str]) -> str:
    """How a listing's address compares with the client's location.

    The city must be one of the address's comma-separated parts (not the street,
    so "Austin Ave" in another city does not count) and must fill that part apart
    from a state or postcode ("Port" is not "Port Townsend"). A stated region
    (state, province or country) must not conflict: "Portland, ME" is not
    "Portland, OR 97201" or "Portland OR 97201".

    Args:
        location: The client's location as entered ("Austin, TX").
        address: The listing's address.

    Returns:
        "match" (city found, region consistent), "region" (another town in the
        stated region), "elsewhere" (another town, no region stated to compare),
        "unknown" (no address or no city to compare) or "conflict".
    """
    segments = [_tokens(s) for s in (address or "").split(",")]
    segments = [s for s in segments if s]
    readings = [(c, r) for c, r in _location_readings(location) if c]
    if not segments or not readings:
        return "unknown"
    results = [_evidence_for(city, region, segments) for city, region in readings]
    # The whole-text reading wins only when it actually finds the city; otherwise a
    # recognised typed state ("Portland ME") must be able to veto.
    return "match" if results[0] == "match" else results[-1]


def _evidence_for(city: List[str], region: List[str], segments: List[List[str]]) -> str:
    """``_location_evidence`` for one reading of the client's location."""
    # The first part is the street when the address has more than one part,
    # unless it holds no house number ("Austin, TX").
    first = 0 if len(segments) == 1 or not any(t.isdigit() for t in segments[0]) else 1

    # An explicit country in the address must agree with a stated country, before
    # any state abbreviation is read ("WA" is both Washington and Western Australia).
    stated = " ".join(region)
    if stated in _COUNTRIES:
        named = {" ".join(_normalize_region_words(seg)) for seg in segments[first:]}
        named &= _COUNTRIES
        if named and stated not in named:
            return "conflict"

    def region_in(later: List[List[str]]) -> Optional[bool]:
        if not region or not later:
            return None
        normed = [_normalize_region_words(s) for s in later]
        if any(_starts_with(s, region) for s in normed):
            return True
        # A country is consistent with one of its own states or provinces.
        subregions = _COUNTRY_SUBREGIONS.get(" ".join(region), frozenset())
        return any(s and s[0] in subregions for s in normed)

    for i in range(first, len(segments)):
        if _starts_with(segments[i], city):
            rest = _normalize_region_words(segments[i][len(city) :])
            if rest and rest[0] in _KNOWN_REGIONS:
                # A state in the same part ("Portland OR 97201") must agree.
                if region and region_in([rest]) is not True:
                    return "conflict"
                return "match"
            if rest and not _is_postcode(rest[0]):
                continue  # "Port" is not "Port Townsend"
            found = region_in(segments[i + 1 :])
            return "conflict" if found is False else "match"
        # A location typed without a comma ("austin tx 78756") can span parts.
        if not region and _starts_with([t for s in segments[i:] for t in s], city):
            return "match"
    if not region:
        return "elsewhere"
    return "region" if region_in(segments[first:]) else "conflict"


def _match_score(
    company_name: str,
    location: str,
    website: Optional[str],
    place: Any,
) -> int:
    """How confidently a Google Maps listing is the client's own business (Bug #359).

    A listing qualifies only when its name matches AND either its address is in the
    client's city or its website is the client's website — and a stated region in
    the client's location never conflicts with the address.

    Among qualifying listings the evidence is weighed both ways: the client's city
    and the client's own website each count for it; an address in another town or
    a different website each count against it; an exact name adds a little. So a
    local branch beats one elsewhere on a shared corporate domain, and the exact
    name on the client's own site beats a local look-alike with another website.

    Args:
        company_name: The client's business name.
        location: The client's location.
        website: The client's website, if known.
        place: A ``GoogleMapsPlace`` (or anything with name/address/website).

    Returns:
        0 when the listing is not the client's; otherwise a positive score.
    """
    name = getattr(place, "name", None)
    if not isinstance(name, str):
        return 0
    name_strength = _name_match_strength(company_name, name)
    if not name_strength:
        return 0
    address = getattr(place, "address", None)
    evidence = _location_evidence(location, address if isinstance(address, str) else None)
    raw_site = getattr(place, "website", None)
    listing_site = raw_site if isinstance(raw_site, str) else None
    site_match = _websites_match(website, listing_site)
    site_conflict = bool(_site_key(website) and _site_key(listing_site)) and not site_match
    if evidence == "conflict" or not (site_match or evidence == "match"):
        return 0
    score = (
        (100 if evidence == "match" else 0)
        + (100 if site_match else 0)
        - (40 if evidence in ("elsewhere", "region") else 0)
        - (60 if site_conflict else 0)
        + 10 * name_strength
    )
    return max(score, 1)


def _listing_matches(
    company_name: str,
    location: str,
    website: Optional[str],
    place: Any,
) -> bool:
    """Whether a Google Maps listing is the client's own business (see ``_match_score``).

    Args:
        company_name: The client's business name.
        location: The client's location.
        website: The client's website, if known.
        place: A ``GoogleMapsPlace`` (or anything with name/address/website).

    Returns:
        True when the listing qualifies.
    """
    return _match_score(company_name, location, website, place) > 0


def find_listing_candidates(
    company_name: str,
    location: str,
    website: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Google Maps listings an operator can confirm as the client's own (Bug #359).

    One Maps search; the matcher above only orders the results and marks the most
    likely one as ``suggested``. It never decides whose reviews are used: an
    operator confirms the listing, and the Business Report reads only that one.

    Args:
        company_name: The client's business name.
        location: The client's location.
        website: The client's website, if known (improves the suggestion).

    Returns:
        Candidates (place_id, name, address, website, rating, reviews_count,
        category, suggested), most likely first. Listings without a place id are
        dropped, since they could never be confirmed.

    Raises:
        RuntimeError: When the Maps search could not run (no key, request failed).
    """
    maps_client = get_google_maps_client()
    places = maps_client.search_local_businesses(
        f"{company_name} {location}", location, max_results=_MAPS_CANDIDATES, raise_errors=True
    )
    scored = [
        (_match_score(company_name, location, website, place), index, place)
        for index, place in enumerate(places or [])
        if getattr(place, "place_id", None)
    ]
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    return [
        {
            "place_id": place.place_id,
            "name": place.name or "",
            "address": place.address or None,
            "website": place.website,
            "rating": place.rating,
            "reviews_count": place.reviews_count,
            "category": place.category,
            "suggested": position == 0 and score > 0,
        }
        for position, (score, _, place) in enumerate(scored)
    ]


class BusinessReportTool(ResearchTool, CommonValidationMixin):
    """Business report generator for company analysis

    This tool:
    1. Searches the web for company information, reviews, and mentions
    2. Pulls Google Maps reviews (if business has a listing)
    3. Uses AI to synthesize findings into actionable insights:
       - How the company is perceived
       - Strengths to advertise
       - Customer pain points
       - Problems the company solves
    """

    @property
    def tool_name(self) -> str:
        return "business_report"

    @property
    def price(self) -> int:
        """Price in credits (50 credits ~ $100-125)"""
        return 50

    def validate_inputs(self, inputs: Dict[str, Any]) -> bool:
        """Validate required inputs

        Required:
        - company_name: Name of the company
        - location: Location of the company

        Optional:
        - max_web_results: Maximum web search results (default: 10)
        - max_reviews: Maximum Google Maps reviews (default: 50)

        Security:
        - Max length checks (prevent DOS)
        - Prompt injection sanitization
        - Type validation
        """
        # Required: company_name
        company_name = inputs.get("company_name")
        if not company_name:
            raise ValueError("company_name is required")

        if not isinstance(company_name, str):
            raise ValueError("company_name must be a string")

        company_name = company_name.strip()
        if not company_name:
            raise ValueError("company_name cannot be empty")

        if len(company_name) < 2:
            raise ValueError("company_name is too short (minimum 2 characters)")

        if len(company_name) > 200:
            raise ValueError("company_name too long (max 200 characters)")

        inputs["company_name"] = company_name

        # Required: location
        location = inputs.get("location")
        if not location:
            raise ValueError("location is required")

        if not isinstance(location, str):
            raise ValueError("location must be a string")

        location = location.strip()
        if not location:
            raise ValueError("location cannot be empty")

        if len(location) < 2:
            raise ValueError("location is too short (minimum 2 characters)")

        if len(location) > 200:
            raise ValueError("location too long (max 200 characters)")

        inputs["location"] = location

        # Optional: max_web_results
        max_web_results = inputs.get("max_web_results", 10)
        if not isinstance(max_web_results, int):
            try:
                max_web_results = int(max_web_results)
            except (ValueError, TypeError):
                raise ValueError("max_web_results must be an integer")

        if not 1 <= max_web_results <= 50:
            raise ValueError("max_web_results must be between 1 and 50")

        inputs["max_web_results"] = max_web_results

        # Optional: max_reviews
        max_reviews = inputs.get("max_reviews", 50)
        if not isinstance(max_reviews, int):
            try:
                max_reviews = int(max_reviews)
            except (ValueError, TypeError):
                raise ValueError("max_reviews must be an integer")

        if not 1 <= max_reviews <= 200:
            raise ValueError("max_reviews must be between 1 and 200")

        inputs["max_reviews"] = max_reviews

        # Optional: the client's operator-confirmed Google listing (Bug #359). The
        # research service sets these from the client record, never from the request.
        status = inputs.get("google_listing_status")
        if status not in (None, "confirmed", "no_listing", "other_subject"):
            raise ValueError(
                "google_listing_status must be 'confirmed', 'no_listing' or 'other_subject'"
            )
        for key, limit in (
            ("google_place_id", 255),
            ("google_listing_name", 255),
            ("google_listing_address", 500),
        ):
            value = inputs.get(key)
            if value is None:
                continue
            if not isinstance(value, str):
                raise ValueError(f"{key} must be a string")
            value = value.strip()
            if len(value) > limit:
                raise ValueError(f"{key} too long (max {limit} characters)")
            inputs[key] = value or None
        if status == "confirmed" and not inputs.get("google_place_id"):
            raise ValueError("google_place_id is required when the listing is confirmed")

        return True

    def run_analysis(self, inputs: Dict[str, Any]) -> BusinessReportOutput:
        """Execute business report analysis

        Steps:
        1. Web search for company information
        2. Reviews from the client's confirmed Google listing (Bug #359)
        3. AI synthesis into structured insights
        """
        company_name = inputs["company_name"]
        location = inputs["location"]
        max_web_results = inputs.get("max_web_results", 10)
        max_reviews = inputs.get("max_reviews", 50)

        logger.info(f"Generating business report for {company_name} in {location}")

        # Step 1: Web search for company information
        web_results = self._search_web(company_name, location, max_web_results)

        # Bug #148: warn when zero location-specific results were found — this
        # usually means the client's location is missing and all results may describe
        # a different business sharing the same name.
        if not web_results:
            logger.warning(
                f"Business Report: no location-matched web results for '{company_name}' in "
                f"'{location}'. Report may reflect a similarly-named business. Ensure the "
                f"client's location is set correctly in their profile."
            )

        # Bug #148: inject known staff names from client brief so Claude can cross-check.
        # The business_description and founder_name fields are injected by research_service
        # via the standard inputs dict — pass them to the synthesis step as context.
        known_staff_hint = inputs.get("founder_name") or ""
        if not known_staff_hint:
            # Try to extract from business_description ("Dr. Kim", "Dr. Smith", etc.)
            import re as _re

            desc = inputs.get("business_description", "")
            names = _re.findall(r"\bDr\.?\s+[A-Z][a-z]+\b", desc)
            known_staff_hint = ", ".join(dict.fromkeys(names))  # unique, ordered

        # Step 2: reviews from the client's confirmed Google listing only (Bug #359).
        # The tool never searches Maps and picks a listing itself.
        maps_data = self._fetch_listing_reviews(
            status=inputs.get("google_listing_status"),
            place_id=inputs.get("google_place_id"),
            listing_name=inputs.get("google_listing_name"),
            listing_address=inputs.get("google_listing_address"),
            max_reviews=max_reviews,
        )

        # Step 3: AI synthesis — pass known staff names so Claude can flag mismatches
        report = self._synthesize_report(
            company_name,
            location,
            web_results,
            maps_data,
            known_staff_hint=known_staff_hint,
        )

        logger.info(f"Business report generated for {company_name}")
        return report

    def _search_web(
        self,
        company_name: str,
        location: str,
        max_results: int,
    ) -> List[Dict[str, Any]]:
        """Search the web for company information

        Args:
            company_name: Name of company
            location: Location of company
            max_results: Maximum results to return

        Returns:
            List of search results with title, snippet, url
        """
        try:
            logger.info(f"Searching web for {company_name} in {location}")

            search_client = get_search_client()

            # Bug #148: include authoritative review sites and location in query so results
            # are specific to this client's location, not other businesses sharing the name.
            query = (
                f'"{company_name}" {location} reviews'
                f" site:google.com OR site:yelp.com OR site:healthgrades.com"
                f" OR site:zocdoc.com OR site:facebook.com"
            )

            response = search_client.search(query, max_results=max_results)

            # Bug #148: Filter results to those that reference the client's location.
            # This prevents data from a similarly-named business in another city from
            # contaminating the report (e.g., multiple "Cascade Family Dentistry" chains).
            location_tokens = {
                tok.lower() for tok in location.replace(",", " ").split() if len(tok) > 2
            }
            results: List[Dict[str, Any]] = []
            for result in response.results:
                combined = (result.title + " " + result.snippet).lower()
                # Keep result if any location token appears in title+snippet, or if we have < 3 results
                if any(tok in combined for tok in location_tokens) or len(results) < 3:
                    results.append(
                        {
                            "title": result.title,
                            "snippet": result.snippet,
                            "url": result.url,
                        }
                    )

            if len(results) < len(response.results):
                logger.info(
                    f"Business Report: filtered {len(response.results) - len(results)} results "
                    f"not matching location '{location}' (prevents data from similarly-named businesses)"
                )

            logger.info(f"Found {len(results)} web results")
            return results

        except Exception as e:
            logger.warning(f"Web search failed: {e}")
            return []

    def _fetch_listing_reviews(
        self,
        status: Optional[str],
        place_id: Optional[str],
        listing_name: Optional[str],
        listing_address: Optional[str],
        max_reviews: int,
    ) -> Dict[str, Any]:
        """Fetch reviews from the client's confirmed Google listing (Bug #359).

        Reviews come only from the listing an operator confirmed for this client.
        With no confirmed listing, or a confirmed "no listing", none are used and
        ``review_source`` says why.

        Args:
            status: "confirmed", "no_listing" or None (never confirmed).
            place_id: The confirmed listing's Google place id.
            listing_name: The confirmed listing's name, for the report.
            listing_address: The confirmed listing's address, for the report.
            max_reviews: Maximum reviews to fetch.

        Returns:
            Dictionary with place_id, rating, total_reviews, reviews and review_source.
        """
        result: Dict[str, Any] = {
            "place_id": None,
            "rating": None,
            "total_reviews": None,
            "reviews": [],
            "review_source": NO_LISTING_CONFIRMED,
        }
        if status == "no_listing":
            result["review_source"] = NO_GOOGLE_LISTING
            return result
        if status == "other_subject":
            result["review_source"] = LISTING_FOR_ANOTHER_SUBJECT
            return result
        if status != "confirmed" or not place_id:
            return result

        listing = " — ".join(x for x in (listing_name, listing_address) if x) or place_id
        result["place_id"] = place_id
        result["review_source"] = f"Google Maps listing confirmed for this client: {listing}"
        unavailable = (
            f"No reviews were used: the client's confirmed Google listing ({listing}) "
            "could not be read, so review evidence is unavailable "
            "(this is not evidence that the business lacks reviews)."
        )
        try:
            maps_client = get_google_maps_client()
            reviews_data = maps_client.get_place_reviews(
                place_id, max_reviews=max_reviews, raise_errors=True
            )
        except Exception as e:
            logger.warning(f"Google Maps review fetch failed for confirmed listing: {e}")
            result["review_source"] = unavailable
            return result

        fetched = getattr(reviews_data, "place", None)
        rating = getattr(fetched, "rating", None)
        count = getattr(fetched, "reviews_count", None)
        reviews = [
            {
                "text": review.text,
                "rating": review.rating,
                "date": review.date or "",
                "author": review.author,
            }
            for review in reviews_data.reviews
        ]
        result["reviews"] = reviews
        result["rating"] = rating if isinstance(rating, (int, float)) else None
        # The provider's count is the total; the rows are a capped sample.
        result["total_reviews"] = max(count, len(reviews)) if isinstance(count, int) else None
        if not reviews:
            if count == 0:
                result["review_source"] = (
                    f"No reviews were found: the client's confirmed Google listing "
                    f"({listing}) has no reviews."
                )
            else:
                result["review_source"] = unavailable
        logger.info(f"Found {len(reviews)} Google Maps reviews on the confirmed listing")
        return result

    def _synthesize_report(
        self,
        company_name: str,
        location: str,
        web_results: List[Dict[str, Any]],
        maps_data: Dict[str, Any],
        known_staff_hint: str = "",
    ) -> BusinessReportOutput:
        """Synthesize web and maps data into structured business report

        Uses Claude AI to analyze all data and extract:
        - Overall perception
        - Perception score (0-100)
        - Perception insights
        - Top strengths to advertise
        - Customer pain points
        - Problems solved

        Args:
            company_name: Name of company
            location: Location of company
            web_results: List of web search results
            maps_data: Google Maps data with reviews

        Returns:
            BusinessReportOutput with structured analysis
        """
        logger.info("Synthesizing business report with AI")

        # Prepare data for AI analysis
        web_summary = self._format_web_results(web_results)
        reviews = maps_data.get("reviews", [])
        # Bug #359: with no reviews from the client's own listing, say so plainly so
        # the model doesn't present opinions, quotes or history as coming from reviews.
        if reviews:
            reviews_summary = self._format_reviews(reviews)
            review_source = maps_data.get("review_source") or "Google Maps"
        else:
            review_source = maps_data.get("review_source") or NO_LISTING_CONFIRMED
            if review_source.startswith("No reviews were"):
                reason = review_source
            else:
                reason = (
                    "No reviews were used: no review text was available for the "
                    f"matched listing ({review_source})."
                )
            reviews_summary = (
                "No customer reviews are available for this analysis. "
                f"{reason} Do not attribute any opinion, quote, history, rating or "
                "reputation to customer reviews; base the analysis only on the web "
                "results above and state that review evidence is missing."
            )
            review_source = reason

        # Build analysis prompt — include known staff hint for entity verification (Bug #148)
        prompt = self._build_analysis_prompt(
            company_name,
            location,
            web_summary,
            reviews_summary,
            maps_data.get("rating"),
            maps_data.get("total_reviews"),
            known_staff_hint=known_staff_hint,
        )

        # Call Claude API with JSON extraction
        try:
            analysis_json = self._call_claude_api(
                prompt=prompt,
                max_tokens=4000,
                temperature=0.4,
                extract_json=True,
            )

            # Add metadata fields
            analysis_json["company_name"] = company_name
            analysis_json["location"] = location
            analysis_json["web_sources_analyzed"] = len(web_results)
            analysis_json["reviews_analyzed"] = len(reviews)
            analysis_json["average_rating"] = maps_data.get("rating")
            analysis_json["total_reviews"] = maps_data.get("total_reviews")
            analysis_json["analysis_date"] = get_analysis_date()
            analysis_json["review_source"] = review_source
            if not reviews:
                # Bug #359: a report with no reviews from this business can't be
                # more than Low confidence, whatever the model said.
                analysis_json["confidence_level"] = "Low"

            # Parse into Pydantic model
            report = BusinessReportOutput(**analysis_json)

            logger.info("Business report synthesis complete")
            return report

        except Exception as e:
            logger.error(f"AI synthesis failed: {e}")

            # Return minimal report on failure
            return BusinessReportOutput(
                company_name=company_name,
                location=location,
                overall_perception="Analysis failed - insufficient data available",
                perception_score=0,
                perception_insights=[],
                top_strengths=[],
                customer_pain_points=[],
                problems_solved=[],
                web_sources_analyzed=len(web_results),
                reviews_analyzed=len(reviews),
                average_rating=maps_data.get("rating"),
                total_reviews=maps_data.get("total_reviews"),
                analysis_date=get_analysis_date(),
                confidence_level="Low",
                review_source=review_source,
            )

    def _format_web_results(self, results: List[Dict[str, Any]]) -> str:
        """Format web search results for AI prompt"""
        if not results:
            return "No web results available."

        formatted = []
        for i, result in enumerate(results, 1):
            formatted.append(
                f"{i}. {result.get('title', 'No title')}\n"
                f"   {result.get('snippet', 'No description')}\n"
                f"   URL: {result.get('url', 'N/A')}"
            )

        return "\n\n".join(formatted)

    def _format_reviews(self, reviews: List[Dict[str, Any]]) -> str:
        """Format Google Maps reviews for AI prompt"""
        if not reviews:
            return "No reviews available."

        formatted = []
        for i, review in enumerate(reviews, 1):
            rating_stars = "⭐" * _star_count(review.get("rating"))
            formatted.append(
                f"{i}. {rating_stars} ({review.get('rating', 'N/A')}/5) - {review.get('author', 'Anonymous')}\n"
                f"   \"{review.get('text', 'No review text')}\""
            )

        return "\n\n".join(formatted)

    def _build_analysis_prompt(
        self,
        company_name: str,
        location: str,
        web_summary: str,
        reviews_summary: str,
        avg_rating: Optional[float],
        total_reviews: Optional[int],
        known_staff_hint: str = "",
    ) -> str:
        """Build AI analysis prompt for business report synthesis"""

        # Get JSON schema for validation
        schema = BusinessReportOutput.model_json_schema()

        # Remove metadata fields that we'll add manually
        schema_str = json.dumps(schema, indent=2)

        # Bug #148: warn Claude about entity disambiguation when a known staff name exists
        entity_guard = ""
        if known_staff_hint:
            entity_guard = (
                f"\nIMPORTANT — ENTITY VERIFICATION: The client's known staff include: {known_staff_hint}. "
                f"If the web results or reviews mention different staff names (e.g. dentists, doctors) "
                f"not matching these, those results likely describe a DIFFERENT business sharing the "
                f"same name. Exclude quotes, reviews, or data that reference unrecognised staff names "
                f"— only synthesise information that plausibly describes THIS specific practice.\n"
            )

        prompt = f"""You are a business analyst specializing in market perception and competitive positioning.

Analyze the following data about {company_name} in {location} and provide a comprehensive business report.
{entity_guard}
WEB SEARCH RESULTS ({len(web_summary.split('URL:'))} sources):
{web_summary}

GOOGLE MAPS REVIEWS (Average: {avg_rating or 'N/A'}/5, Total Reviews: {total_reviews or 'N/A'}):
{reviews_summary}

Provide a comprehensive business report analysis with these sections:

1. PERCEPTION ANALYSIS
   - overall_perception: 2-3 sentence summary of how the company is viewed
   - perception_score: 0-100 score (100 = excellent reputation)
   - perception_insights: 3-5 specific insights categorized as positive/negative/neutral
     Each insight should include:
     * category: "positive", "negative", or "neutral"
     * insight: The specific perception point
     * source_count: Approximate number of sources mentioning this (estimate from reviews/web)
     * confidence: "High", "Medium", or "Low"

2. STRENGTHS TO ADVERTISE
   - Identify 3-5 core strengths this company should promote
   - For each strength provide:
     * strength: The strength or differentiator
     * evidence: List of 2-4 supporting evidence points from sources
     * recommended_messaging: How to message this in marketing (1-2 sentences)
     * target_audience: Who this resonates with

3. CUSTOMER PAIN POINTS
   - Identify 3-5 key pain points from customer feedback
   - For each pain point:
     * pain_point: Description of the pain point
     * frequency: "High", "Medium", or "Low" (how often mentioned)
     * severity: "High", "Medium", or "Low" (impact level)
     * customer_quotes: List of 1-3 direct quotes mentioning this (if available)

4. PROBLEMS SOLVED
   - Identify 3-5 problems the company solves for customers
   - For each problem:
     * problem: The problem description
     * solution_approach: How the company solves it
     * value_proposition: The value delivered
     * differentiation: How this differs from competitors

5. CONFIDENCE LEVEL
   - confidence_level: "High", "Medium", or "Low" based on data quality and quantity

IMPORTANT INSTRUCTIONS:
- ONLY use information from the provided sources above
- Do NOT invent or hallucinate insights not supported by the data
- If data is limited, reflect that in lower confidence levels and fewer insights
- Extract direct quotes from reviews when available for customer_quotes
- Be specific and actionable in recommendations
- Return ONLY valid JSON matching this schema (no markdown, no explanatory text):

{schema_str}

Return your analysis as valid JSON only:"""

        return prompt

    def generate_reports(self, analysis: BusinessReportOutput) -> Dict[str, Path]:
        """Generate output files

        Creates:
        - JSON: Machine-readable structured data
        - Markdown: Human-readable formatted report
        - TXT: Plain text summary

        Args:
            analysis: BusinessReportOutput from run_analysis()

        Returns:
            Dictionary mapping format to file path
        """
        logger.info("Generating business report output files")

        outputs = {}

        # JSON output (full structured data)
        json_path = self._save_json(
            analysis.model_dump(),
            f"business_report_{analysis.company_name.lower().replace(' ', '_')}.json",
        )
        outputs["json"] = json_path

        # Markdown output (formatted report)
        markdown_content = self._format_markdown_report(analysis)
        markdown_path = self._save_markdown(
            markdown_content,
            f"business_report_{analysis.company_name.lower().replace(' ', '_')}.md",
        )
        outputs["markdown"] = markdown_path

        # Text output (plain text summary)
        text_content = self._format_text_report(analysis)
        text_path = self._save_text(
            text_content,
            f"business_report_{analysis.company_name.lower().replace(' ', '_')}.txt",
        )
        outputs["txt"] = text_path

        logger.info(f"Generated {len(outputs)} output files")
        return outputs

    def _format_markdown_report(self, report: BusinessReportOutput) -> str:
        """Format business report as Markdown"""

        sections = []

        # Header
        sections.append(
            self._create_markdown_header(f"Business Report: {report.company_name}", level=1)
        )
        sections.append(f"**Location:** {report.location}\n")
        sections.append(f"**Analysis Date:** {report.analysis_date}\n")
        sections.append(f"**Confidence Level:** {report.confidence_level}\n\n")

        # Data sources
        sections.append(self._create_markdown_header("Data Sources", level=2))
        sections.append(f"- Web sources analyzed: {report.web_sources_analyzed}\n")
        sections.append(f"- Reviews analyzed: {report.reviews_analyzed}\n")
        if report.average_rating:
            sections.append(f"- Average rating: {report.average_rating:.1f}/5.0\n")
        if report.total_reviews:
            sections.append(f"- Total reviews: {report.total_reviews}\n")
        if report.review_source:
            sections.append(f"- Review source: {report.review_source}\n")
        sections.append("\n")

        # Executive Summary
        sections.append(self._create_markdown_header("Executive Summary", level=2))
        sections.append(f"**Perception Score:** {report.perception_score}/100\n\n")
        sections.append(f"{report.overall_perception}\n\n")

        # Perception Insights
        sections.append(self._create_markdown_header("Perception Analysis", level=2))
        for insight in report.perception_insights:
            emoji = (
                "✅"
                if insight.category == "positive"
                else "⚠️" if insight.category == "negative" else "ℹ️"
            )
            sections.append(
                f"{emoji} **{insight.category.title()}** (Confidence: {insight.confidence})\n"
            )
            sections.append(f"- {insight.insight}\n")
            sections.append(f"- Mentioned by {insight.source_count} sources\n\n")

        # Strengths to Advertise
        sections.append(self._create_markdown_header("Strengths to Advertise", level=2))
        for i, strength in enumerate(report.top_strengths, 1):
            sections.append(self._create_markdown_header(f"{i}. {strength.strength}", level=3))
            sections.append(f"**Target Audience:** {strength.target_audience}\n\n")
            sections.append(f"**Recommended Messaging:**\n{strength.recommended_messaging}\n\n")
            sections.append("**Evidence:**\n")
            sections.append(self._format_markdown_list(strength.evidence))
            sections.append("\n")

        # Customer Pain Points
        sections.append(self._create_markdown_header("Customer Pain Points", level=2))
        for i, pain in enumerate(report.customer_pain_points, 1):
            sections.append(self._create_markdown_header(f"{i}. {pain.pain_point}", level=3))
            sections.append(f"**Frequency:** {pain.frequency} | **Severity:** {pain.severity}\n\n")
            if pain.customer_quotes:
                sections.append("**Customer Quotes:**\n")
                for quote in pain.customer_quotes:
                    sections.append(f'> "{quote}"\n\n')

        # Problems Solved
        sections.append(self._create_markdown_header("Problems Solved", level=2))
        for i, problem in enumerate(report.problems_solved, 1):
            sections.append(self._create_markdown_header(f"{i}. {problem.problem}", level=3))
            sections.append(f"**Solution Approach:** {problem.solution_approach}\n\n")
            sections.append(f"**Value Proposition:** {problem.value_proposition}\n\n")
            sections.append(f"**Differentiation:** {problem.differentiation}\n\n")

        return "".join(sections)

    def _format_text_report(self, report: BusinessReportOutput) -> str:
        """Format business report as plain text"""

        lines = []

        # Header
        lines.append("=" * 80)
        lines.append(f"BUSINESS REPORT: {report.company_name.upper()}")
        lines.append("=" * 80)
        lines.append(f"Location: {report.location}")
        lines.append(f"Analysis Date: {report.analysis_date}")
        lines.append(f"Confidence Level: {report.confidence_level}")
        lines.append(f"Perception Score: {report.perception_score}/100")
        if report.review_source:
            lines.append(f"Review Source: {report.review_source}")
        lines.append("")

        # Executive Summary
        lines.append("-" * 80)
        lines.append("EXECUTIVE SUMMARY")
        lines.append("-" * 80)
        lines.append(report.overall_perception)
        lines.append("")

        # Strengths
        lines.append("-" * 80)
        lines.append("TOP STRENGTHS TO ADVERTISE")
        lines.append("-" * 80)
        for i, strength in enumerate(report.top_strengths, 1):
            lines.append(f"\n{i}. {strength.strength}")
            lines.append(f"   Target Audience: {strength.target_audience}")
            lines.append(f"   Messaging: {strength.recommended_messaging}")
        lines.append("")

        # Pain Points
        lines.append("-" * 80)
        lines.append("CUSTOMER PAIN POINTS")
        lines.append("-" * 80)
        for i, pain in enumerate(report.customer_pain_points, 1):
            lines.append(f"\n{i}. {pain.pain_point}")
            lines.append(f"   Frequency: {pain.frequency} | Severity: {pain.severity}")
        lines.append("")

        # Problems Solved
        lines.append("-" * 80)
        lines.append("PROBLEMS SOLVED")
        lines.append("-" * 80)
        for i, problem in enumerate(report.problems_solved, 1):
            lines.append(f"\n{i}. {problem.problem}")
            lines.append(f"   Value: {problem.value_proposition}")
        lines.append("")

        lines.append("=" * 80)

        return "\n".join(lines)
