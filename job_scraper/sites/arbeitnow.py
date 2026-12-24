import hashlib
import html
import json
from datetime import datetime, timezone
from typing import Any, Iterator

from job_scraper.core.html_markdown import html_to_markdown
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.core.workplace import FULLY_REMOTE, classify_workplace
from job_scraper.sites.base import FetchStrategy, SiteAdapter, fetch_page


class ArbeitnowAdapter(SiteAdapter):
    site_id = "arbeitnow"
    base_url = "https://www.arbeitnow.com"
    fetch_strategy = FetchStrategy.STATIC
    # Thousands of open postings: no screenshots.
    screenshot_selector = None
    # The API is rate limited: no daily refetch of thousands of pages. A removed
    # posting leaves the complete feed and goes stale.
    recheck_expiry = False
    LISTING_URL = "https://www.arbeitnow.com/api/job-board-api"

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}

    def list_postings(self) -> Iterator[ListingStub]:
        jobs: dict[str, dict[str, Any]] = {}
        url: str | None = self.LISTING_URL
        number = 1
        while url:
            data = json.loads(fetch_page(self.fetch_strategy, url))
            for job in data["data"]:
                if job.get("slug") and job.get("url"):
                    jobs[self._listing_id(job["slug"])] = job
            number += 1
            more = data["data"] and data["links"].get("next")
            url = f"{self.LISTING_URL}?page={number}" if more else None
        self._jobs = jobs
        # The API has no sort parameter and its pages overlap in time.
        for listing_id, job in sorted(
            jobs.items(), key=lambda item: item[1].get("created_at") or 0, reverse=True
        ):
            yield ListingStub(listing_id=listing_id, detail_url=job["url"], title=job["title"])

    def _listing_id(self, slug: str) -> str:
        # Slugs can be too long for a filename and their numbers are not unique.
        return hashlib.sha1(slug.encode()).hexdigest()[:12]

    def parse_detail(self, stub: ListingStub, page: Any) -> JobPosting:
        job = self._jobs[stub.listing_id]
        tags = job.get("tags") or []
        job_types = job.get("job_types") or []
        location = job.get("location") or None
        workplace = classify_workplace(location, *tags, *job_types)
        if workplace is None and job.get("remote"):
            workplace = FULLY_REMOTE
        created = job.get("created_at")
        description = job.get("description") or ""
        # Some source boards deliver their HTML entity-escaped.
        if description.lstrip().startswith("&lt;"):
            description = html.unescape(description)
        return JobPosting(
            site_id=self.site_id,
            listing_id=stub.listing_id,
            source_url=job["url"],
            title=job["title"],
            client=job.get("company_name") or None,
            category=", ".join(tags) or None,
            location=location,
            workplace=workplace,
            posted_date=(
                datetime.fromtimestamp(created, timezone.utc).date().isoformat()
                if created
                else None
            ),
            description=html_to_markdown(description),
            extra_fields={"job_types": ", ".join(job_types)} if job_types else {},
        )
