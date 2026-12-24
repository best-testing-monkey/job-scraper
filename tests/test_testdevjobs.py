from pathlib import Path
from unittest.mock import patch

from job_scraper.core.models import ListingStub
from job_scraper.sites.base import FetchStrategy
from job_scraper.sites.testdevjobs import TestDevJobsAdapter as Adapter

FIXTURES = Path(__file__).parent / "fixtures" / "testdevjobs"
URL = "https://testdevjobs.com/job/x-{}/"


def parse(listing_id: str):
    page = (FIXTURES / f"detail_{listing_id}.html").read_bytes()
    stub = ListingStub(listing_id=listing_id, detail_url=URL.format(listing_id), title="")
    return Adapter().parse_detail(stub, page)


def test_attributes() -> None:
    assert Adapter.site_id == "testdevjobs"
    assert Adapter.fetch_strategy == FetchStrategy.STATIC
    assert Adapter.screenshot_selector is None
    assert Adapter.recheck_expiry is False


def test_list_postings_follows_pages_newest_first() -> None:
    pages = {
        Adapter.LISTING_URL: (FIXTURES / "listing.html").read_bytes(),
        Adapter.LISTING_URL + "/2": (FIXTURES / "listing_2.html").read_bytes(),
    }
    with patch(
        "job_scraper.sites.testdevjobs.fetch_page", side_effect=lambda _s, url: pages[url]
    ) as fetch:
        stubs = list(Adapter().list_postings())
    ids = [int(s.listing_id) for s in stubs]
    assert fetch.call_count == 2
    assert len(ids) == 74 and ids[0] == 32966
    assert ids == sorted(ids, reverse=True)
    assert stubs[0].title == "Staff Software Development Engineer in Test (Staff SDET)"
    assert stubs[0].detail_url.startswith("https://testdevjobs.com/job/")


def test_parse_detail() -> None:
    posting = parse("32966")
    assert posting.title == "Staff Software Development Engineer in Test (Staff SDET)"
    assert posting.source_url == URL.format("32966")
    assert posting.client == "FOX Corporation"
    assert posting.location == "Los Angeles, California, US"
    assert posting.workplace is None  # the default "On-Site" badge
    assert posting.rate == "114000-170000 USD/YEAR"
    assert posting.posted_date == "2026-12-24"
    assert posting.skills[:2] == ["AWS", "Microservices"]
    assert posting.extra_fields == {"employmentType": "FULL_TIME", "validThrough": "2027-02-22"}
    assert "OVERVIEW OF THE COMPANY" in posting.description


def test_remote_posting_takes_location_from_header() -> None:
    posting = parse("32963")
    assert posting.workplace == "Fully Remote"
    assert posting.location == "United States"
