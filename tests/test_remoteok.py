import json
from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from job_scraper.core.gone import expiry_notice
from job_scraper.sites.base import FetchStrategy
from job_scraper.sites.remoteok import RemoteOkAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "remoteok"


def scrape():
    adapter = RemoteOkAdapter()
    feed = (FIXTURES / "listing.json").read_bytes()
    with patch("job_scraper.sites.remoteok.fetch_page", return_value=feed):
        stubs = list(adapter.list_postings())
    return stubs, {s.listing_id: adapter.parse_detail(s, b"") for s in stubs}


def test_attributes() -> None:
    assert RemoteOkAdapter.site_id == "remoteok"
    assert RemoteOkAdapter.fetch_strategy == FetchStrategy.STATIC


def test_list_postings_newest_first_without_the_notice() -> None:
    stubs, _ = scrape()
    assert [s.listing_id for s in stubs] == ["1139474", "1139473", "1139468"]
    assert stubs[0].title == "Sr Payroll Analyst"
    assert stubs[0].detail_url == (
        "https://remoteok.com/remote-jobs/remote-sr-payroll-analyst-cdw-1139474"
    )


def test_parse_detail() -> None:
    posting = scrape()[1]["1139474"]
    assert posting.title == "Sr Payroll Analyst"
    assert posting.client == "CDW"
    assert posting.source_url == (
        "https://remoteok.com/remote-jobs/remote-sr-payroll-analyst-cdw-1139474"
    )
    assert posting.location == "US Only"
    assert posting.workplace == "Fully Remote"
    assert posting.posted_date == "2026-12-23"
    assert posting.rate is None
    assert posting.skills[0] == "programming"
    assert "Senior Payroll Analyst" in posting.description


def test_salary_and_missing_location() -> None:
    posting = scrape()[1]["1139468"]
    assert posting.rate == "200000-240000"
    assert posting.location is None
    assert posting.workplace == "Fully Remote"


def test_anti_spam_tag_and_broken_encoding_are_removed() -> None:
    raw = json.loads((FIXTURES / "listing.json").read_text())[1:]
    assert all("Please mention the word" in j["description"] for j in raw)
    for posting in scrape()[1].values():
        assert "Please mention the word" not in posting.description
        assert "â\x80" not in posting.description
        assert "Ã\x97" not in posting.description


def test_closed_posting_has_an_expiry_notice() -> None:
    closed = (FIXTURES / "detail_1.html").read_bytes()
    still_open = (FIXTURES / "detail_1139474.html").read_bytes()
    notice = expiry_notice(closed, RemoteOkAdapter.expired_selectors)
    assert notice.startswith("Looks like this career opportunity is no longer available")
    assert expiry_notice(still_open, RemoteOkAdapter.expired_selectors) is None


@pytest.mark.parametrize("listing_id", ["1139474", "1139436"])
def test_screenshot_selector_matches_one_element(listing_id: str) -> None:
    page = (FIXTURES / f"detail_{listing_id}.html").read_bytes()
    soup = BeautifulSoup(page, "html.parser")
    assert len(soup.select(RemoteOkAdapter.screenshot_selector)) == 1
