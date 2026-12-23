"""Known and excluded listings are not fetched again."""

from unittest.mock import patch

import pytest

from job_scraper.core.db import JobRepository
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.pipeline import run_site
from job_scraper.sites.base import FetchStrategy, SiteAdapter


class Adapter(SiteAdapter):
    site_id = "fake-site"
    base_url = "https://fake-site.example.com"
    fetch_strategy = FetchStrategy.STATIC

    def __init__(self, ids, excluded=()):
        self.ids = ids
        self.excluded = set(excluded)

    def list_postings(self):
        for i in self.ids:
            yield ListingStub(listing_id=i, detail_url=f"{self.base_url}/{i}", title=i)

    def parse_detail(self, stub, page):
        return JobPosting(
            site_id=self.site_id,
            listing_id=stub.listing_id,
            source_url=stub.detail_url,
            title=stub.title,
            description="geen zzp" if stub.listing_id in self.excluded else "work",
        )


@pytest.fixture
def scrape(tmp_path):
    repo = JobRepository(str(tmp_path / "s.db"))
    jobs_dir = str(tmp_path / "jobs")
    runs = iter(range(1, 100))

    def go(adapter, **kwargs):
        with patch("job_scraper.pipeline.fetch_page", return_value=b"") as fetch:
            counters = run_site(
                adapter, repo, jobs_dir, f"2026-01-{next(runs):02d}", **kwargs
            )
        fetched = [c.args[1].rsplit("/", 1)[1] for c in fetch.call_args_list]
        return counters, fetched

    go.repo, go.jobs = repo, tmp_path / "jobs"
    return go


def test_only_new_listings_are_fetched(scrape):
    scrape(Adapter(["a"]))
    counters, fetched = scrape(Adapter(["a", "b"]))
    assert fetched == ["b"]
    assert (counters["seen"], counters["known"], counters["written"]) == (2, 1, 1)
    assert counters["stale_marked"] == 0


def test_refresh_fetches_everything(scrape):
    scrape(Adapter(["a"]))
    counters, fetched = scrape(Adapter(["a"]), refresh=True)
    assert fetched == ["a"] and counters["known"] == 0


def test_reappeared_stale_listing_is_fetched(scrape):
    scrape(Adapter(["a", "b"]))
    assert scrape(Adapter(["a"]))[0]["stale_marked"] == 1
    assert scrape(Adapter(["a", "b"]))[1] == ["b"]


def test_missing_markdown_is_fetched_again(scrape):
    scrape(Adapter(["a"]))
    next(scrape.jobs.glob("*.md")).unlink()
    assert scrape(Adapter(["a"]))[1] == ["a"]
    assert list(scrape.jobs.glob("*.md"))


def test_excluded_listing_is_fetched_once(scrape):
    scrape(Adapter(["a"], excluded=["a"]))
    counters, fetched = scrape(Adapter(["a"], excluded=["a"]))
    assert fetched == [] and counters["excluded"] == 1


def test_refresh_forgets_an_exclusion_that_no_longer_applies(scrape):
    scrape(Adapter(["a"], excluded=["a"]))
    scrape(Adapter(["a"]), refresh=True)
    assert scrape.repo.excluded_listings("fake-site") == set()
    assert scrape(Adapter(["a"]))[1] == []
