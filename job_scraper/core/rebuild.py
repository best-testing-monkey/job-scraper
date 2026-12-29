import sys
from pathlib import Path

import jobstore
from job_scraper.core.db import JobRepository
from job_scraper.core.markdown_export import file_slug
from job_scraper.core.location import add_location
from job_scraper.core.models import ListingStub
import job_scraper.core.markdown_export as markdown_export
from job_scraper.sites.registry import SITE_REGISTRY


NOT_REBUILDABLE: dict[str, str] = {
    "remoteok": "parse_detail reads the feed cached by list_postings (not saved)",
    "arbeitnow": "parse_detail reads the API record cached by list_postings (not saved)",
    "working_nomads": "Parse detail reads cache from list_postings (not saved)",
    "tender_link": "Parse detail reads cache from list_postings (not saved)",
    "stone_interim": "parse_detail needs the human LinkUrl from the listing sitemap, which is not saved in raw/ — re-scrape instead",
}


def _existing_screenshot(md_path: Path) -> str | None:
    """Return the value of the '- Screenshot:' header bullet in an existing
    markdown file, so a rebuild does not drop it."""
    if not md_path.is_file():
        return None
    for line in md_path.read_text().splitlines():
        if line.startswith("## "):
            break
        if line.startswith("- Screenshot:"):
            return line[len("- Screenshot:"):].strip() or None
    return None


def rebuild_site(site_id: str, repo: JobRepository, jobs_dir: str, raw_dir: str) -> dict[str, int]:
    """Re-run each adapter's parse_detail over raw pages saved in raw_dir/site_id/
    and rewrite matching markdown files and DB rows.

    Returns dict with keys: rebuilt, skipped_no_db, skipped_duplicate, errors
    (all ints).
    """
    if site_id in NOT_REBUILDABLE:
        raise ValueError(f"Site {site_id} cannot be rebuilt from raw: {NOT_REBUILDABLE[site_id]}")

    if site_id not in SITE_REGISTRY:
        raise ValueError(f"Site {site_id} not in SITE_REGISTRY")

    counters = {
        "rebuilt": 0,
        "skipped_no_db": 0,
        "skipped_duplicate": 0,
        "errors": 0,
    }

    adapter_class = SITE_REGISTRY[site_id]
    adapter = adapter_class()

    raw_site_dir = jobstore.path(raw_dir) / site_id
    if not raw_site_dir.exists():
        return counters

    db_rows = repo.site_rows(site_id)

    for raw_file in raw_site_dir.iterdir():
        if not raw_file.is_file():
            continue

        ext = raw_file.suffix.lstrip('.')
        if ext not in ('html', 'json'):
            continue

        stem = raw_file.stem

        matching_row = None
        for row in db_rows:
            listing_id, title, source_url, last_seen_at, duplicate_of, is_stale, stale_since = row
            expected_stem = f"{site_id}-{listing_id}-{file_slug(title)}"
            if expected_stem == stem:
                matching_row = (listing_id, title, source_url, last_seen_at, duplicate_of, is_stale, stale_since)
                break

        if matching_row is None:
            counters["skipped_no_db"] += 1
            continue

        listing_id, title, source_url, last_seen_at, duplicate_of, is_stale, stale_since = matching_row

        try:
            page_bytes = raw_file.read_bytes()
            stub = ListingStub(
                listing_id=listing_id,
                detail_url=source_url,
                title=title,
            )
            posting = add_location(adapter.parse_detail(stub, page_bytes))
        except Exception as e:
            print(f"Error parsing {raw_file.name}: {e}", file=sys.stderr)
            counters["errors"] += 1
            continue

        if duplicate_of is not None:
            counters["skipped_duplicate"] += 1
            continue

        repo.upsert(posting, seen_at=last_seen_at)
        repo.set_stale_state(site_id, listing_id, is_stale, stale_since)
        markdown_export.write(
            posting,
            jobs_dir,
            screenshot=_existing_screenshot(jobstore.path(jobs_dir) / markdown_export.filename_for(posting)),
            stale_since=stale_since if is_stale and stale_since else None,
        )
        counters["rebuilt"] += 1

    # Rewriting a file drops its expiry line.
    for expired_site, listing_id, title, expired_at, reason in repo.list_expired():
        if expired_site == site_id:
            markdown_export.set_expired_line(
                str(markdown_export.md_path_for(jobs_dir, site_id, listing_id, title)),
                markdown_export.expired_line(expired_at, reason),
            )

    return counters
