import html
import json
import re
from typing import Any, Iterator

from job_scraper.core.html_markdown import html_to_markdown
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.core.workplace import FULLY_REMOTE, classify_workplace
from job_scraper.sites.base import FetchStrategy, SiteAdapter, fetch_page

# The feed appends an anti-spam instruction to every description. Its tag encodes
# the requester's IP address, so keeping it would also change the content hash.
_APPLY_TAG = re.compile(r"Please mention the word.*?see they.{1,8}?re human\.", re.DOTALL)
# UTF-8 bytes that the feed hands out as one Latin-1 character each.
_MOJIBAKE = re.compile(r"[\xc2-\xf4][\x80-\xbf]{1,3}")


def _repair(match: re.Match) -> str:
    try:
        return match.group(0).encode("latin-1").decode("utf-8")
    except UnicodeDecodeError:
        return match.group(0)


def _text(value: str | None) -> str:
    return _MOJIBAKE.sub(_repair, html.unescape(value or "")).strip()


class RemoteOkAdapter(SiteAdapter):
    site_id = "remoteok"
    base_url = "https://remoteok.com"
    fetch_strategy = FetchStrategy.STATIC
    # Descriptions come in either wrapper. The browser appends other jobs' rows
    # below this one, so the capture takes the first match.
    screenshot_selector = "tr.expand div.description > :is(div.markdown, div.html)"
    screenshot_hide_selectors = ("div.company_profile",)  # floats over the text
    # A closed posting still answers 200; its row is marked closed.
    expired_selectors = ("tr.job.closed + tr.expand div.description", "tr.job.closed")
    LISTING_URL = "https://remoteok.com/api"
    partial_listing = True  # the feed holds only the newest 100

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}

    def list_postings(self) -> Iterator[ListingStub]:
        feed = json.loads(fetch_page(self.fetch_strategy, self.LISTING_URL))
        # The first element is the API's terms notice, not a job.
        jobs = [j for j in feed if j.get("id") and j.get("url")]
        for job in sorted(jobs, key=lambda j: j.get("epoch") or 0, reverse=True):
            listing_id = str(job["id"])
            self._jobs[listing_id] = job
            yield ListingStub(
                listing_id=listing_id,
                detail_url=re.sub(r"(?i)^https://remoteok\.com", self.base_url, job["url"]),
                title=_text(job.get("position")),
            )

    def parse_detail(self, stub: ListingStub, page: Any) -> JobPosting:
        job = self._jobs[stub.listing_id]
        location = _text(job.get("location")) or None
        low, high = job.get("salary_min"), job.get("salary_max")
        description = _APPLY_TAG.sub("", _MOJIBAKE.sub(_repair, job.get("description") or ""))
        return JobPosting(
            site_id=self.site_id,
            listing_id=stub.listing_id,
            source_url=stub.detail_url,
            title=_text(job.get("position")),
            client=_text(job.get("company")) or None,
            location=location,
            # A remote-only board: no signal still means remote.
            workplace=classify_workplace(location) or FULLY_REMOTE,
            rate=f"{low}-{high}" if low and high else None,
            posted_date=(job.get("date") or "")[:10] or None,
            skills=[_text(t) for t in job.get("tags") or []],
            description=html_to_markdown(description).strip(),
        )
