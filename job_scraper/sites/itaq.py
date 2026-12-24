import json
import re
from typing import Any, Iterator

from bs4 import BeautifulSoup

from job_scraper.core.html_markdown import html_to_markdown
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.core.workplace import classify_workplace
from job_scraper.sites.base import FetchStrategy, SiteAdapter, fetch_page

_PAGE_SIZE = 50  # the API's maximum


class ItaqAdapter(SiteAdapter):
    site_id = "itaq"
    base_url = "https://leveranciersportaal.itaq.nl"
    fetch_strategy = FetchStrategy.STATIC
    screenshot_selector = "div.etalage-detail-omschrijving"
    # Some postings have no description at all.
    screenshot_skip_selectors = ("article:not(:has(div.etalage-detail-omschrijving))",)
    listing_paths = ("/opdrachten",)
    gone_markers = ("Opdracht niet gevonden",)
    # The public API behind www.itaq.nl/opdrachten; robots.txt allows it by name.
    LISTING_URL = "https://leveranciersportaal.itaq.nl/api/publiek/opdrachten"

    def list_postings(self) -> Iterator[ListingStub]:
        jobs: dict[str, dict[str, Any]] = {}
        offset = 0
        while True:
            url = f"{self.LISTING_URL}?limit={_PAGE_SIZE}&offset={offset}"
            data = json.loads(fetch_page(self.fetch_strategy, url))
            page = data.get("opdrachten") or []
            for job in page:
                if job.get("uid") and job.get("slug"):
                    jobs[job["uid"]] = job
            offset += len(page)
            if not page or offset >= data.get("total", 0):
                break
        # The API has no sort parameter and returns no particular order.
        for job in sorted(
            jobs.values(), key=lambda j: j.get("gepubliceerdOp") or "", reverse=True
        ):
            yield ListingStub(
                listing_id=job["uid"],
                detail_url=f"{self.base_url}/opdrachten/{job['slug']}",
                title=job.get("titel") or "",
            )

    def parse_detail(self, stub: ListingStub, page: Any) -> JobPosting:
        soup = BeautifulSoup(page, "html.parser")
        data = self._job_posting(soup)
        heading = soup.select_one("h1.etalage-detail-titel")
        body = soup.select_one(self.screenshot_selector)
        category = soup.select_one("span.etalage-chip-functiegroep")
        sector = soup.select_one("span.etalage-chip-sector")

        grid = {}
        for label in soup.select("span.etalage-detail-label"):
            value = label.find_next_sibling("span")
            if value:
                grid[label.get_text(strip=True)] = value.get_text(strip=True)
        info = {}
        for item in body.select("li") if body else []:
            strong = item.find("strong")
            if strong and strong.get_text(strip=True).endswith(":"):
                key = strong.get_text(strip=True)[:-1]
                info[key] = item.get_text(" ", strip=True).split(":", 1)[1].strip()

        location = grid.get("Locatie")
        if location == "Niet gespecificeerd":
            location = None
        extra_fields = {}
        for key, value in (
            ("Sector", sector.get_text(strip=True) if sector else None),
            ("Startdatum", grid.get("Startdatum")),
            ("ZZP", info.get("ZZP")),
            ("Verlenging", info.get("Verlenging")),
            ("Thuiswerken", info.get("Thuiswerken")),
            ("Deadline", data.get("validThrough")),
        ):
            if value:
                extra_fields[key] = value

        return JobPosting(
            site_id=self.site_id,
            listing_id=stub.listing_id,
            source_url=stub.detail_url,
            title=heading.get_text(strip=True) if heading else stub.title,
            category=category.get_text(strip=True) if category else None,
            location=location,
            workplace=self._workplace(info.get("Thuiswerken"), location),
            hours=grid.get("Uren per week"),
            duration=grid.get("Duur"),
            posted_date=data.get("datePosted"),
            description=html_to_markdown(str(body)).strip() if body else "",
            scrape_note="Client name is only visible after login.",
            extra_fields=extra_fields,
        )

    def _job_posting(self, soup: BeautifulSoup) -> dict[str, Any]:
        for script in soup.select('script[type="application/ld+json"]'):
            data = json.loads(script.string or "{}")
            if data.get("@type") == "JobPosting":
                return data
        return {}

    def _workplace(self, homeworking: str | None, location: str | None) -> str | None:
        """From the "Thuiswerken" line: days at home per week, or a Dutch phrase."""
        text = (homeworking or "").lower()
        if re.match(r"(0 dagen|nee\b)", text):
            return classify_workplace("on-site")
        if re.search(r"volledig (remote|thuis)", text):
            return classify_workplace("remote")
        if re.search(r"hybride|deels|[1-4] dag|offsite werken bespreekbaar: ja", text):
            return classify_workplace("hybrid")
        return classify_workplace(location)
