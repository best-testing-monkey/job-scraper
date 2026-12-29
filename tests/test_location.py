import pytest

from job_scraper.core.db import JobRepository
from job_scraper.core.location import add_location
from job_scraper.core.markdown_export import render
from job_scraper.core.models import JobPosting
from job_scraper.core.workplace import FULLY_REMOTE, HYBRID, ON_SITE, classify_workplace


def _posting(**kwargs):
    return JobPosting(site_id="s", listing_id="1", source_url="u", title="t", **kwargs)


def test_add_location_fills_fields_and_markdown():
    posting = add_location(_posting(location="Cuijk", workplace=HYBRID))
    assert (posting.city, posting.country, posting.timezone) == ("Cuijk", "NL", "UTC+1")
    text = render(posting)
    assert "- City: Cuijk\n- Country: NL\n- Timezone: UTC+1\n- Workplace: Hybrid" in text


def test_adapter_country_wins():
    posting = add_location(_posting(location="Bergen", country="Norway"))
    assert (posting.city, posting.country) == ("Bergen", "NO")


def test_derived_fields_leave_content_hash_alone_and_are_stored(tmp_path):
    posting = _posting(location="Cuijk", workplace=HYBRID)
    before = posting.content_hash()
    add_location(posting)
    assert posting.content_hash() == before
    repo = JobRepository(str(tmp_path / "s.db"))
    repo.upsert(posting, seen_at="2026-01-01")
    repo.upsert(posting, seen_at="2026-01-02")
    row = repo.conn.execute("SELECT city, country, timezone, workplace FROM jobs").fetchone()
    assert tuple(row) == ("Cuijk", "NL", "UTC+1", HYBRID)


@pytest.mark.parametrize("text, expected", [
    ("Hybride", HYBRID), ("deels thuiswerken", HYBRID), ("thuiswerken mogelijk", HYBRID),
    ("volledig thuiswerken", FULLY_REMOTE), ("Werken op locatie", ON_SITE),
])
def test_dutch_workplace_terms(text, expected):
    assert classify_workplace(text) == expected
