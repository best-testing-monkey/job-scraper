import json
from pathlib import Path
from unittest.mock import patch

from job_scraper.core.models import ListingStub
from job_scraper.sites.arbeitnow import ArbeitnowAdapter
from job_scraper.sites.base import FetchStrategy

FIXTURES = Path(__file__).parent / "fixtures" / "arbeitnow"
FIRST, PLAIN, REMOTE, HYBRID = "56a4bfbc3632", "3277d99916df", "79c91db4644d", "814bef4ddc7c"


def fetch(strategy, url):
    name = "listing_2.json" if url.endswith("?page=2") else "listing.json"
    return (FIXTURES / name).read_bytes()


def listed() -> tuple[ArbeitnowAdapter, list[ListingStub]]:
    adapter = ArbeitnowAdapter()
    with patch("job_scraper.sites.arbeitnow.fetch_page", side_effect=fetch) as mock:
        stubs = list(adapter.list_postings())
    assert mock.call_count == 2  # stops where there is no next link
    return adapter, stubs


def parse(listing_id: str):
    adapter, stubs = listed()
    stub = next(s for s in stubs if s.listing_id == listing_id)
    return adapter.parse_detail(stub, b"")


def test_attributes() -> None:
    assert ArbeitnowAdapter.site_id == "arbeitnow"
    assert ArbeitnowAdapter.fetch_strategy == FetchStrategy.STATIC
    assert ArbeitnowAdapter.screenshot_selector is None
    assert ArbeitnowAdapter.recheck_expiry is False


def test_list_postings_unique_and_newest_first() -> None:
    _, stubs = listed()
    assert [s.listing_id for s in stubs] == [PLAIN, FIRST, HYBRID, REMOTE]
    for stub in stubs:
        assert stub.detail_url.startswith("https://www.arbeitnow.")
        assert "/jobs/companies/" in stub.detail_url


def test_empty_page_ends_pagination() -> None:
    page = json.dumps({"data": [], "links": {"next": "x"}}).encode()
    with patch("job_scraper.sites.arbeitnow.fetch_page", return_value=page) as mock:
        assert list(ArbeitnowAdapter().list_postings()) == []
    assert mock.call_count == 1


def test_parse_detail() -> None:
    posting = parse(FIRST)
    assert posting.title == "Senior AI Transformation Lead"
    assert posting.client == "Resonance"
    assert posting.category == "Transformation"
    assert posting.location == "Berlin"
    assert posting.workplace is None
    assert posting.posted_date == "2026-12-24"
    assert posting.extra_fields == {"job_types": "Full Time"}
    assert posting.source_url == (
        "https://www.arbeitnow.com/jobs/companies/resonance/"
        "senior-ai-transformation-lead-berlin-410310"
    )
    assert posting.description and "<p" not in posting.description


def test_workplace() -> None:
    assert parse(REMOTE).workplace == "Fully Remote"
    assert parse(HYBRID).workplace == "Hybrid"
    assert parse(PLAIN).workplace is None


def test_entity_escaped_description() -> None:
    adapter, stubs = listed()
    adapter._jobs[FIRST]["description"] = "&lt;h2&gt;The role&lt;/h2&gt;&lt;p&gt;R&amp;amp;D work&lt;/p&gt;"
    stub = next(s for s in stubs if s.listing_id == FIRST)
    description = adapter.parse_detail(stub, b"").description
    assert "The role" in description and "R&D work" in description
    assert "<" not in description and "&" not in description.replace("R&D", "")
