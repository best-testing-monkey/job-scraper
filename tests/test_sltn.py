from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from job_scraper.core.models import ListingStub
from job_scraper.sites.base import FetchStrategy
from job_scraper.sites.sltn import SltnAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "sltn"
URL = "https://sltn.catsone.nl/careers/6575/jobs/{}-x"


def parse(listing_id: str):
    page = (FIXTURES / f"detail_{listing_id}.html").read_bytes()
    stub = ListingStub(listing_id=listing_id, detail_url=URL.format(listing_id), title="")
    return SltnAdapter().parse_detail(stub, page)


def test_attributes() -> None:
    assert SltnAdapter.site_id == "sltn"
    assert SltnAdapter.fetch_strategy == FetchStrategy.STATIC


def test_list_postings_newest_first() -> None:
    page = (FIXTURES / "listing.html").read_bytes()
    with patch("job_scraper.sites.sltn.fetch_page", return_value=page):
        stubs = list(SltnAdapter().list_postings())
    ids = [s.listing_id for s in stubs]
    assert len(ids) == 12 and ids[0] == "1069897"
    assert ids == sorted(ids, key=int, reverse=True)
    assert stubs[0].title == "Projectmanager Inspectie NWDW"
    assert stubs[0].detail_url == (
        "https://sltn.catsone.nl/careers/6575/jobs/1069897-Projectmanager-Inspectie-NWDW"
    )


def test_parse_detail() -> None:
    posting = parse("1069897")
    assert posting.title == "Projectmanager Inspectie NWDW"
    assert posting.source_url == URL.format("1069897")
    assert posting.location == "Groningen, Groningen"
    assert posting.workplace is None
    assert posting.hours == "36"
    assert posting.duration == "01-02-2027 tm 31-07-2027 met optie verlenging"
    assert posting.posted_date == "2026-12-24"
    assert posting.extra_fields == {"ZZP": "Nee", "Deadline": "6 januari 2027, voor 16:00 uur"}
    assert "Besluitvorming borgen" in posting.description


def test_remote_next_to_a_city_is_hybrid() -> None:
    posting = parse("1069340")
    assert posting.location == "Den Haag/Remote, Zuid Holland"
    assert posting.workplace == "Hybrid"


@pytest.mark.parametrize("listing_id", ["1069897", "1069340", "1069564"])
def test_description_has_no_recruiter_contact_details(listing_id: str) -> None:
    description = parse(listing_id).description
    for text in ("Test Persoon", "test@example.com", "06-00000000", "Met vriendelijke groet"):
        assert text not in description
    assert "Stuur ons uiterlijk" in description


def test_screenshot_selector_matches_one_element() -> None:
    soup = BeautifulSoup((FIXTURES / "detail_1069897.html").read_bytes(), "html.parser")
    assert len(soup.select(SltnAdapter.screenshot_selector)) == 1
