import re
from datetime import datetime, timezone
from typing import Any, Iterator

from bs4 import BeautifulSoup

from job_scraper.core.html_markdown import html_to_markdown
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.core.workplace import HYBRID, classify_workplace
from job_scraper.sites.base import FetchStrategy, SiteAdapter, fetch_page

# The posting date is only in the page's embedded data, as epoch milliseconds.
_DATE_POSTED = re.compile(r'\\"datePosted\\",\[\\"D\\",(\d+)')
# Everything from here on is the recruiter's sign-off with contact details.
_SIGN_OFF = re.compile(r"\n[*\s]*(Voor reactie en/of|Met vriendelijke groet).*", re.DOTALL)


class SltnAdapter(SiteAdapter):
    site_id = "sltn"
    base_url = "https://sltn.catsone.nl"
    fetch_strategy = FetchStrategy.STATIC
    screenshot_selector = "main#job hr + div.job-description"
    listing_paths = ("/careers/6575", "/careers/6575-SLTN")
    LISTING_URL = "https://sltn.catsone.nl/careers/6575-SLTN"

    def list_postings(self) -> Iterator[ListingStub]:
        page = fetch_page(self.fetch_strategy, self.LISTING_URL)
        soup = BeautifulSoup(page, "html.parser")
        # The portal already sorts newest first.
        for row in soup.select("div.jobs-table a.table-row"):
            href = row.get("href", "")
            title = row.select_one("div.title-cell")
            match = re.search(r"/jobs/(\d+)-", href)
            if not match or not title:
                continue
            yield ListingStub(
                listing_id=match.group(1),
                detail_url=self.base_url + href,
                title=title.get_text(strip=True),
            )

    def parse_detail(self, stub: ListingStub, page: Any) -> JobPosting:
        text = page.decode("utf-8", errors="replace") if isinstance(page, bytes) else page
        soup = BeautifulSoup(text, "html.parser")
        heading = soup.select_one("main#job div.job-header h1")
        tag = soup.select_one("main#job ul.job-tags li")
        body = soup.select_one(self.screenshot_selector)

        location = tag.get_text(strip=True) if tag else None
        description = _SIGN_OFF.sub("", html_to_markdown(str(body))).strip() if body else ""
        # "Den Haag/Remote" means an office plus remote work.
        if location and re.search(r"/\s*remote|remote\s*/", location, re.IGNORECASE):
            workplace = HYBRID
        else:
            workplace = classify_workplace(location)

        plain = body.get_text("\n").replace("\xa0", " ") if body else ""
        details = plain[plain.rfind("nzetgegevens"):] if "nzetgegevens" in plain else ""
        extra_fields = {}
        for key, pattern in (
            ("ZZP", r"ZZP:\s*([^\n]+)"),
            ("Deadline", r"uiterlijk\s+(.+?\d{1,2}[:.]?\d{0,2}\s*uur)"),
        ):
            found = re.search(pattern, details)
            if found:
                extra_fields[key] = " ".join(found.group(1).split())
        hours = re.search(r"(\d+)\s*uur per week", details)
        duration = re.search(r"\d{1,2}-\d{1,2}-\d{4}\s+(?:tm|tot en met)\s+[^\n]+", details)
        posted = _DATE_POSTED.search(text)

        return JobPosting(
            site_id=self.site_id,
            listing_id=stub.listing_id,
            source_url=stub.detail_url,
            title=heading.get_text(strip=True) if heading else stub.title,
            location=location,
            workplace=workplace,
            hours=hours.group(1) if hours else None,
            duration=" ".join(duration.group(0).split()) if duration else None,
            posted_date=(
                datetime.fromtimestamp(int(posted.group(1)) / 1000, timezone.utc).date().isoformat()
                if posted
                else None
            ),
            description=description,
            extra_fields=extra_fields,
        )
