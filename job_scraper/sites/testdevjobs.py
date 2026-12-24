import json
import re
from typing import Any, Iterator

from bs4 import BeautifulSoup

from job_scraper.core.html_markdown import html_to_markdown
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.core.workplace import ON_SITE, classify_workplace
from job_scraper.sites.base import FetchStrategy, SiteAdapter, fetch_page

_PAGE_LINK = re.compile(r"^/software-testing-jobs/(\d+)/?$")


def _ld_json(soup: BeautifulSoup, kind: str) -> dict[str, Any]:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "", strict=False)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == kind:
            return data
    return {}


class TestDevJobsAdapter(SiteAdapter):
    site_id = "testdevjobs"
    base_url = "https://testdevjobs.com"
    fetch_strategy = FetchStrategy.STATIC
    # Thousands of open postings: no screenshots and no daily refetch of each. A
    # removed posting leaves the complete listing and goes stale.
    screenshot_selector = None
    recheck_expiry = False
    LISTING_URL = "https://testdevjobs.com/software-testing-jobs"

    def list_postings(self) -> Iterator[ListingStub]:
        seen: set[str] = set()
        number, last = 1, 1
        while number <= last:
            url = self.LISTING_URL if number == 1 else f"{self.LISTING_URL}/{number}"
            soup = BeautifulSoup(fetch_page(self.fetch_strategy, url), "html.parser")
            items = _ld_json(soup, "ItemList").get("itemListElement") or []
            if not items:
                break
            pages = [
                int(found.group(1))
                for link in soup.find_all("a", href=True)
                if (found := _PAGE_LINK.match(link["href"]))
            ]
            last = max([last, *pages])
            number += 1
            # Newest first; a posting added during the run shifts others a page on.
            for item in items:
                match = re.search(r"-(\d+)/?$", item.get("url", ""))
                if match and match.group(1) not in seen:
                    seen.add(match.group(1))
                    yield ListingStub(match.group(1), item["url"], item.get("name", ""))

    def parse_detail(self, stub: ListingStub, page: Any) -> JobPosting:
        soup = BeautifulSoup(page, "html.parser")
        job = _ld_json(soup, "JobPosting")
        place = job.get("jobLocation") or {}
        if isinstance(place, list):
            place = place[0] if place else {}
        address = place.get("address") or {}
        location = ", ".join(
            address[key]
            for key in ("addressLocality", "addressRegion", "addressCountry")
            if address.get(key)
        )
        header = soup.find("h1")
        tags = header.parent.select("span.tag") if header else []
        badge = next((t.get_text(strip=True) for t in tags if "🌐" in t.get_text()), None)
        workplace = classify_workplace(badge)
        # "On-Site" is the site's default, also shown on hybrid jobs.
        if workplace == ON_SITE:
            workplace = None
        if not location:
            # Some postings name their country only in the header.
            pin = next((t for t in tags if "📍" in t.get_text()), None)
            parts = [p.strip(" ,📍") for p in pin.stripped_strings] if pin else []
            location = ", ".join(p for p in parts if p)
        salary = job.get("baseSalary") or {}
        value = salary.get("value") or {}
        rate = None
        if value.get("minValue") and value.get("maxValue"):
            rate = (
                f"{value['minValue']}-{value['maxValue']} "
                f"{salary.get('currency', '')}/{value.get('unitText', '')}".strip(" /")
            )
        extra_fields = {
            key: str(job[key]) for key in ("employmentType", "validThrough") if job.get(key)
        }
        return JobPosting(
            site_id=self.site_id,
            listing_id=stub.listing_id,
            source_url=stub.detail_url,
            title=(job.get("title") or stub.title).strip(),
            client=(job.get("hiringOrganization") or {}).get("name") or None,
            location=location or None,
            workplace=workplace,
            rate=rate,
            posted_date=job.get("datePosted") or None,
            skills=[s.strip() for s in (job.get("skills") or "").split(",") if s.strip()],
            description=html_to_markdown(job.get("description") or "").strip(),
            extra_fields=extra_fields,
        )
