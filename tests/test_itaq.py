import json
from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from job_scraper.core.models import ListingStub
from job_scraper.sites.base import FetchStrategy
from job_scraper.sites.itaq import ItaqAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "itaq"
HYBRID_ID = "ayOxhdFBDfMyJhPn"
OPEN_ID = "itf2022d6235faa7"
URLS = {
    HYBRID_ID: "https://leveranciersportaal.itaq.nl/opdrachten/ayOxhdFBDfMyJhPn-business-analist-architect",
    OPEN_ID: "https://leveranciersportaal.itaq.nl/opdrachten/itf2022d6235faa7-teammanager-apr",
}


def parse(listing_id: str):
    page = (FIXTURES / f"detail_{listing_id}.html").read_bytes()
    stub = ListingStub(listing_id=listing_id, detail_url=URLS[listing_id], title="")
    return ItaqAdapter().parse_detail(stub, page)


def test_attributes() -> None:
    assert ItaqAdapter.site_id == "itaq"
    assert ItaqAdapter.fetch_strategy == FetchStrategy.STATIC
    assert not ItaqAdapter.partial_listing
    assert ItaqAdapter.listing_paths == ("/opdrachten",)
    assert ItaqAdapter.gone_markers == ("Opdracht niet gevonden",)


def test_list_postings_reads_all_pages_newest_first() -> None:
    pages = [(FIXTURES / n).read_bytes() for n in ("listing.json", "listing_2.json")]
    with patch("job_scraper.sites.itaq.fetch_page", side_effect=pages) as fetch:
        stubs = list(ItaqAdapter().list_postings())
    assert [c.args[1].split("?")[1] for c in fetch.call_args_list] == [
        "limit=50&offset=0",
        "limit=50&offset=2",
    ]
    dates = {
        j["uid"]: j["gepubliceerdOp"] for p in pages for j in json.loads(p)["opdrachten"]
    }
    ids = [s.listing_id for s in stubs]
    assert ids == sorted(dates, key=dates.get, reverse=True)
    assert {s.listing_id: s.detail_url for s in stubs}[HYBRID_ID] == URLS[HYBRID_ID]


def test_parse_detail() -> None:
    posting = parse(HYBRID_ID)
    assert posting.title == "Business Analist / Architect"
    assert posting.source_url == URLS[HYBRID_ID]
    assert posting.client is None
    assert posting.category == "Analist Business / Informatie / Proces (mining)"
    assert posting.location == "Apeldoorn"
    assert posting.workplace == "Hybrid"
    assert posting.hours == "36"
    assert posting.duration == "6 maanden"
    assert posting.posted_date == "2026-12-17"
    assert posting.extra_fields["ZZP"] == "Nee"
    assert posting.extra_fields["Deadline"] == "2026-12-24"
    assert posting.extra_fields["Sector"] == "Rijksoverheid"
    assert posting.description.startswith("**Achtergrond**")
    assert "Inloggen" not in posting.description


def test_parse_detail_without_workplace_signal() -> None:
    posting = parse(OPEN_ID)
    assert posting.title == "Teammanager APR"
    assert posting.location == "Zuid-Holland"
    assert posting.workplace is None
    assert posting.hours is None


def test_screenshot_selector_matches_one_element() -> None:
    for listing_id in URLS:
        soup = BeautifulSoup((FIXTURES / f"detail_{listing_id}.html").read_bytes(), "html.parser")
        assert len(soup.select(ItaqAdapter.screenshot_selector)) == 1


@pytest.mark.parametrize(
    "homeworking, expected",
    [
        ("0 dagen per week, in overleg met de behoeftesteller", "On-site"),
        ("Nee", "On-site"),
        ("1 dag per week, in overleg met de behoeftesteller", "Hybrid"),
        ("2 dagen per week, in overleg met de behoeftesteller", "Hybrid"),
        ("Hybride werken bespreekbaar", "Hybrid"),
        ("Offsite werken bespreekbaar: Ja", "Hybrid"),
        (None, None),
    ],
)
def test_workplace_from_homeworking_line(homeworking, expected) -> None:
    assert ItaqAdapter()._workplace(homeworking, "Utrecht") == expected
