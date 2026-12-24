import json
import re
from typing import Any, Iterator

from bs4 import BeautifulSoup

from job_scraper.core.html_markdown import html_to_markdown
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.core.workplace import classify_workplace
from job_scraper.sites.base import FetchStrategy, SiteAdapter, fetch_page

_QUERY = "per_page=100&orderby=date&order=desc&_fields=id,date,slug,link,title"
# Client assignments end with the recruiter's invitation to get in touch.
_SIGN_OFF = re.compile(
    r"\n[*•\s]*(Vragen over deze aanvraag|Voor andere aanvragen zie|Reageer op deze opdracht).*",
    re.DOTALL,
)
_EMAIL_OR_PHONE = re.compile(r"[\w.+-]+@[\w-]+\.\w+|(\+31|\b06)[\s()\d-]{8,}")
_DATE_PUBLISHED = re.compile(r'"datePublished":"(\d{4}-\d{2}-\d{2})')


class DivetroAdapter(SiteAdapter):
    site_id = "divetro"
    base_url = "https://divetro.nl"
    fetch_strategy = FetchStrategy.STATIC
    # Assignments have the text in a 9/12 column beside the recruiter's details;
    # DiVetro's own vacancies use the whole width.
    screenshot_selector = (
        "div.post_text_inner div.wpb-content-wrapper .vc_col-sm-9, "
        "div.post_text_inner div.wpb-content-wrapper:not(:has(.vc_col-sm-9))"
    )
    listing_paths = ("/opdrachten", "/vacatures")
    # Client assignments, and the posts in the "vacatures" category (17).
    LISTING_URL = f"https://divetro.nl/wp-json/wp/v2/vacature?{_QUERY}"
    OWN_VACANCIES_URL = f"https://divetro.nl/wp-json/wp/v2/posts?categories=17&{_QUERY}"

    def list_postings(self) -> Iterator[ListingStub]:
        posts = self._fetch_all(self.LISTING_URL) + self._fetch_all(self.OWN_VACANCIES_URL)
        for post in sorted(posts, key=lambda p: p["date"], reverse=True):
            # An unfilled example page that the site never lists.
            if post["slug"] == "vacature-template":
                continue
            yield ListingStub(
                listing_id=str(post["id"]),
                detail_url=post["link"],
                title=BeautifulSoup(post["title"]["rendered"], "html.parser").get_text(),
            )

    def _fetch_all(self, url: str) -> list[dict]:
        posts: list[dict] = []
        number = 1
        while True:
            suffix = f"&page={number}" if number > 1 else ""
            batch = json.loads(fetch_page(self.fetch_strategy, url + suffix))
            # A page past the end answers with an error object, not a list.
            if not isinstance(batch, list):
                return posts
            posts += batch
            if len(batch) < 100:
                return posts
            number += 1

    def parse_detail(self, stub: ListingStub, page: Any) -> JobPosting:
        text = page.decode("utf-8", errors="replace") if isinstance(page, bytes) else page
        soup = BeautifulSoup(text, "html.parser")

        heading = soup.select_one(".entry_title")
        if heading and (date := heading.select_one(".entry_date")):
            date.extract()
        body = soup.select_one(self.screenshot_selector)
        markdown = html_to_markdown(str(body)) if body else ""
        description = "\n".join(
            line
            for line in _SIGN_OFF.sub("", markdown).split("\n")
            if not _EMAIL_OR_PHONE.search(line)
        ).strip()

        plain = description.replace("*", "")
        start = self._field(plain, r"Startdatum")
        end = self._field(plain, r"Einddatum|Initiële inhuurtermijn[^:\n]*|Duur")
        location = self._field(plain, r"Locatie")
        hours = re.search(
            r"\d+(\s*[-–]\s*\d+)?", self._field(plain, r"Aantal uur[^:\n]*|Uren[^:\n]*") or ""
        )
        extra_fields = {
            key: value
            for key, label in (
                ("Inzetvorm", r"Inzetvorm"),
                ("Schaal", r"Schaal"),
                ("Deadline", r"Deadline[^:\n]*|Uiterlijke indieningsdatum[^:\n]*"),
            )
            if (value := self._field(plain, label))
        }
        published = _DATE_PUBLISHED.search(text)

        return JobPosting(
            site_id=self.site_id,
            listing_id=stub.listing_id,
            source_url=stub.detail_url,
            title=heading.get_text(" ", strip=True) if heading else stub.title,
            location=location,
            workplace=classify_workplace((location or "").lower().replace("hybride", "hybrid")),
            hours=hours.group(0) if hours else None,
            duration=" – ".join(v for v in (start, end) if v) or None,
            posted_date=published.group(1) if published else None,
            description=description,
            extra_fields=extra_fields,
        )

    def _field(self, text: str, label: str) -> str | None:
        """The value after "Label:" at the start of a line."""
        found = re.search(rf"^(?:{label})[ \t]*:[ \t]*(\S.*?)[ \t]*$", text, re.MULTILINE)
        return found.group(1) if found else None
