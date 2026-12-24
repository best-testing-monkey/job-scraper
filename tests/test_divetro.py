from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from job_scraper.core.models import ListingStub
from job_scraper.sites.base import FetchStrategy
from job_scraper.sites.divetro import DivetroAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "divetro"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fake_fetch(strategy, url):
    return fixture("vacancies.json" if url == DivetroAdapter.OWN_VACANCIES_URL else "listing.json")


def parse(name: str, listing_id: str):
    url = f"https://divetro.nl/vacature/{listing_id}/"
    stub = ListingStub(listing_id=listing_id, detail_url=url, title="")
    return DivetroAdapter().parse_detail(stub, fixture(f"detail_{name}.html"))


def test_attributes() -> None:
    assert DivetroAdapter.site_id == "divetro"
    assert DivetroAdapter.fetch_strategy == FetchStrategy.STATIC


def test_list_postings_both_kinds_newest_first_without_template() -> None:
    with patch("job_scraper.sites.divetro.fetch_page", side_effect=fake_fetch):
        stubs = list(DivetroAdapter().list_postings())
    ids = [s.listing_id for s in stubs]
    assert len(ids) == 23 and len(set(ids)) == 23
    assert ids[0] == "48039" and ids[-1] == "25924"
    assert "33163" not in ids
    assert stubs[0].detail_url == (
        "https://divetro.nl/vacature/medewerker-informatievoorziening-archiefmigratie/"
    )
    assert all(s.detail_url.startswith("https://divetro.nl/") for s in stubs)


def test_listing_follows_pages_until_a_short_one() -> None:
    full = b"[" + b",".join(
        b'{"id":%d,"date":"2026-01-01","slug":"s","link":"https://divetro.nl/x/","title":{"rendered":"t"}}' % i
        for i in range(100)
    ) + b"]"
    urls: list[str] = []

    def fetch(strategy, url):
        urls.append(url)
        return full if url == DivetroAdapter.LISTING_URL else b"[]"

    with patch("job_scraper.sites.divetro.fetch_page", side_effect=fetch):
        assert len(list(DivetroAdapter().list_postings())) == 100
    assert urls[1] == DivetroAdapter.LISTING_URL + "&page=2"


def test_parse_assignment() -> None:
    posting = parse("48039", "48039")
    assert posting.title == "Medewerker Informatievoorziening, Archiefmigratie"
    assert posting.location == "Utrecht / hybride"
    assert posting.workplace == "Hybrid"
    assert posting.hours == "36"
    assert posting.duration == (
        "1 februari 2027 – 30 juni 2027 (5 maanden, optie op verlenging tot uiterlijk 30 juni 2030)"
    )
    assert posting.posted_date == "2026-12-24"
    assert posting.extra_fields["Deadline"] == "5 januari 2027"
    assert posting.extra_fields["Schaal"] == "11 (cao Rijk)"
    assert posting.extra_fields["Inzetvorm"].startswith("alleen loondienst")
    assert "archiefmigratie" in posting.description


def test_parse_assignment_with_other_labels() -> None:
    posting = parse("48035", "48035")
    assert posting.hours == "24"
    assert posting.location == "Den Haag/hybride"
    assert posting.duration == "16-11-2026 – 6 maanden (met optie op verlenging 1 x 6 maanden)"
    assert posting.extra_fields == {"Deadline": "dinsdag 29 december 09:00 uur."}


def test_parse_own_vacancy_has_no_signals() -> None:
    posting = parse("vacancy", "44932")
    assert posting.title == "Vacature – Senior Analist"
    assert posting.workplace is None and posting.location is None and posting.hours is None
    assert posting.posted_date == "2025-10-02"
    assert "complexe bedrijfsprocessen" in posting.description


@pytest.mark.parametrize("name", ["48039", "48035", "vacancy"])
def test_description_has_no_contact_details(name: str) -> None:
    description = parse(name, "1").description
    for text in ("Test Persoon", "@", "06 00 00", "Reageer op deze opdracht"):
        assert text not in description


@pytest.mark.parametrize("name", ["48039", "48035", "vacancy"])
def test_screenshot_selector_matches_one_element(name: str) -> None:
    soup = BeautifulSoup(fixture(f"detail_{name}.html"), "html.parser")
    assert len(soup.select(DivetroAdapter.screenshot_selector)) == 1
