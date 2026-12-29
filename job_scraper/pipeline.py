import sys
from collections.abc import Callable
from datetime import datetime, timedelta

import jobstore
from jobstore.files import staged

from job_scraper.core import throttle
from job_scraper.core.location import add_location
from job_scraper.core.db import JobRepository
from job_scraper.core.filters import apply_dedup
from job_scraper.core.markdown_export import (
    expired_line,
    filename_for,
    md_path_for,
    screenshot_relpath,
    set_expired_line,
    set_stale_line,
    source_line_differs,
    stem_for,
    write,
)
from job_scraper.core.raw_export import write as write_raw
from job_scraper.core.robots import robots_allowed
from job_scraper.core.screenshots import capture_element
from job_scraper.sites.base import (
    FetchStrategy,
    PostingGone,
    SiteAdapter,
    check_posting,
    fetch_page,
)
from job_scraper.sites.registry import SITE_REGISTRY


# Listings not stored yet whose detail page one run fetches, per site. The rest
# wait for a later run.
MAX_NEW_PER_RUN = 300
# An open posting's detail page is fetched again once this old.
RECHECK_AFTER = timedelta(hours=24)
# As long as the app still shows a delisted posting.
STALE_STILL_OPEN = timedelta(days=2)


def _expire(repo, adapter, jobs_dir, listing_id, reason, checked_at, today) -> bool:
    """Record that a stored posting is over. False if there is no such posting."""
    title = repo.title_of(adapter.site_id, listing_id)
    if title is None:
        return False
    repo.mark_expired(adapter.site_id, listing_id, checked_at, today, reason)
    set_expired_line(
        str(md_path_for(jobs_dir, adapter.site_id, listing_id, title)),
        expired_line(today, reason),
    )
    print(f"Notice: {adapter.site_id} {listing_id} has expired: {reason}", file=sys.stderr)
    return True


def _recheck(adapter, repo, jobs_dir, run_started_at, today, gone, counters) -> None:
    """Expire what is gone: the postings in `gone` ({listing_id: reason}, found
    while scraping) and the stored ones whose detail page is due for a check."""
    now = datetime.fromisoformat(run_started_at)
    due = []
    if adapter.recheck_expiry:
        due = repo.due_for_check(
            adapter.site_id,
            (now - RECHECK_AFTER).isoformat(),
            (datetime.fromisoformat(today) - STALE_STILL_OPEN).date().isoformat(),
        )
    if due:
        print(f"{adapter.site_id}: rechecking {len(due)} stored postings", file=sys.stderr)
    # A missing page or a redirect can also be an outage or a block, so these
    # wait until the whole site has been looked at. A notice cannot.
    unsure: dict[str, str] = {}

    def found(listing_id, reason):
        if reason.startswith("notice "):
            counters["expired"] += _expire(
                repo, adapter, jobs_dir, listing_id, reason, run_started_at, today
            )
        else:
            unsure[listing_id] = reason

    for listing_id, reason in gone.items():
        found(listing_id, reason)
    for listing_id, _title, url in due:
        if listing_id in gone or not url.startswith(("http://", "https://")):
            continue
        state, reason = check_posting(
            adapter.fetch_strategy, url, adapter.gone_check(listing_id)
        )
        counters["rechecked"] += 1
        if state == "gone":
            found(listing_id, reason)
        elif state == "live":
            repo.mark_checked(adapter.site_id, listing_id, run_started_at)
        else:
            counters["check_failed"] += 1
            why = reason.split(":")[0]  # "http 403", "TimeoutError"
            failures = counters.setdefault("failures", {})
            failures[why] = failures.get(why, 0) + 1

    fetched = (
        counters["rechecked"] + counters["seen"] - counters["known"] - counters.get("deferred", 0)
    )
    if len(unsure) >= 10 and len(unsure) * 2 > fetched:
        print(
            f"Warning: {adapter.site_id}: {len(unsure)} of {fetched} pages are missing or "
            "redirect; treating as an outage/block, not marking them expired",
            file=sys.stderr,
        )
        counters["expired_suppressed"] = len(unsure)
        return
    for listing_id, reason in unsure.items():
        counters["expired"] += _expire(
            repo, adapter, jobs_dir, listing_id, reason, run_started_at, today
        )


def run_site(
    adapter: SiteAdapter,
    repo: JobRepository,
    jobs_dir: str,
    run_started_at: str,
    raw_dir: str | None = None,
    screenshots_dir: str | None = None,
    today: str | None = None,
    counters: dict | None = None,
    refresh: bool = False,
) -> dict:
    """Stored postings not fetched for 24 hours are checked again and marked
    expired when their page is gone or says so (see _recheck).
    Unless refresh is True, a ListingStub that is already known gets no
    detail fetch: a non-stale stored row (with its markdown file, if it is not
    a duplicate) only has last_seen_at updated. Changes to such postings, and their removal while the
    site still lists them, are then not noticed.
    At most MAX_NEW_PER_RUN listings without a stored row are fetched; the
    others are counted as "deferred". Adapters yield newest first, so the
    newest are stored first and later runs work through the rest.
    For each other ListingStub from adapter.list_postings(): fetch its detail
    page via fetch_page(adapter.fetch_strategy, stub.detail_url); if
    raw_dir is set, save the raw fetched bytes via raw_export.write(
    posting, page, raw_dir) unconditionally (before exclusion/dedup), so
    the raw page is captured regardless of downstream filtering — that
    filtering logic can change later and raw storage shouldn't have to be
    re-scraped to catch up. Then call adapter.parse_detail(stub, page) and
    store every posting: posting, dup_id = apply_dedup(posting, repo); changed =
    repo.upsert(posting, seen_at=run_started_at); if dup_id is not None:
    repo.set_duplicate_of(posting.site_id, posting.listing_id, dup_id) —
    and do NOT export markdown for a duplicate, regardless of `changed`.
    If not a duplicate and changed: call markdown_export.write(posting,
    jobs_dir). After the loop, call
    repo.mark_stale_not_seen_since(adapter.site_id, run_started_at,
    stale_on=today) after collecting repo.list_newly_stale(...); each newly
    stale posting gets a '- Stale since: <today>' markdown bullet, and an
    unchanged non-duplicate posting seen live loses any such bullet. `today`
    defaults to the local date (YYYY-MM-DD) and is injectable for tests.
    Returns a dict of counters: {"seen": int, "deferred": int,
    "duplicates": int, "written": int, "stale_marked": int,
    "newly_stale": int, "screenshots_taken": int, "screenshots_failed": int,
    "screenshots_skipped": int, ...}."""
    if today is None:
        today = datetime.now().date().isoformat()
    if counters is None:
        counters = {}
    counters.update(
        {
            "seen": 0,
            "deferred": 0,
            "duplicates": 0,
            "written": 0,
            "stale_marked": 0,
            "newly_stale": 0,
            "screenshots_taken": 0,
            "screenshots_failed": 0,
            "screenshots_skipped": 0,
            "gone": 0,
            "gone_suppressed": 0,
            "known": 0,
            "rechecked": 0,
            "check_failed": 0,
            "expired": 0,
        }
    )
    gone_ids: list[str] = []
    known_ids: list[str] = []
    gone_reasons: dict[str, str] = {}
    stored = {row[0] for row in repo.site_rows(adapter.site_id)}
    new_fetches = 0
    known = {} if refresh else repo.known_listings(adapter.site_id)
    if known:
        exported = {p.name for p in jobstore.path(jobs_dir).glob("*.md")}
        # A run killed between storing and exporting leaves a row without a
        # file: fetch those again.
        known = {
            listing_id
            for listing_id, (title, duplicate) in known.items()
            if duplicate
            or md_path_for(jobs_dir, adapter.site_id, listing_id, title).name in exported
        }

    for stub in adapter.list_postings():
        counters["seen"] += 1
        if stub.listing_id in known:
            known_ids.append(stub.listing_id)
            counters["known"] += 1
            continue
        if stub.listing_id not in stored:
            if new_fetches >= MAX_NEW_PER_RUN:
                counters["deferred"] += 1
                continue
            new_fetches += 1
        try:
            page = fetch_page(
                adapter.fetch_strategy,
                stub.detail_url,
                gone_check=adapter.gone_check(stub.listing_id),
            )
        except PostingGone as exc:
            counters["gone"] += 1
            gone_ids.append(stub.listing_id)
            gone_reasons[stub.listing_id] = exc.reason
            print(
                f"Notice: {adapter.site_id} {stub.listing_id} is gone ({exc.reason})",
                file=sys.stderr,
            )
            continue
        posting = add_location(adapter.parse_detail(stub, page))
        notice = adapter.expiry_of(stub.listing_id)
        if notice:
            # Not stored if new; a stored one is marked expired below.
            gone_reasons[stub.listing_id] = notice
            continue

        if raw_dir:
            write_raw(posting, page, raw_dir, ext=adapter.raw_format)

        posting, dup_id = apply_dedup(posting, repo)
        changed = repo.upsert(posting, seen_at=run_started_at)
        repo.mark_checked(posting.site_id, posting.listing_id, run_started_at)

        if dup_id is not None:
            repo.set_duplicate_of(posting.site_id, posting.listing_id, dup_id)
            counters["duplicates"] += 1
        elif changed or source_line_differs(
            str(jobstore.path(jobs_dir) / filename_for(posting)), posting.source_url
        ):
            screenshot = None
            if screenshots_dir and adapter.screenshot_selector:
                stem = stem_for(posting)
                out_path = jobstore.path(screenshots_dir) / f"{stem}.png"
                try:
                    throttle.before()
                    with staged(out_path) as target:
                        ok = capture_element(
                            posting.source_url,
                            adapter.screenshot_selector,
                            target,
                            stealth=adapter.fetch_strategy == FetchStrategy.STEALTH,
                            hide_selectors=adapter.screenshot_hide_selectors,
                            pre_actions=adapter.screenshot_pre_actions,
                            skip_selectors=adapter.screenshot_skip_selectors,
                            min_height=adapter.screenshot_min_height,
                            gone_check=adapter.gone_check(posting.listing_id),
                        )
                except Exception as exc:
                    print(f"Warning: screenshot failed for {stem}: {exc}", file=sys.stderr)
                    ok = False
                if ok is True:
                    counters["screenshots_taken"] += 1
                elif ok is False:
                    counters["screenshots_failed"] += 1
                elif ok is None:
                    counters["screenshots_skipped"] += 1
                if (ok is True or out_path.exists()) and ok is not None:
                    screenshot = screenshot_relpath(stem)
            write(posting, jobs_dir, screenshot=screenshot)
            counters["written"] += 1
        else:
            set_stale_line(
                str(md_path_for(jobs_dir, posting.site_id, posting.listing_id, posting.title)),
                None,
            )
            set_expired_line(
                str(md_path_for(jobs_dir, posting.site_id, posting.listing_id, posting.title)),
                None,
            )

    repo.touch_seen(adapter.site_id, known_ids, run_started_at)

    if len(gone_ids) >= 10 and len(gone_ids) * 2 > counters["seen"] - counters["known"] - counters["deferred"]:
        print(
            f"Warning: {adapter.site_id}: {len(gone_ids)} of {counters['seen']} postings "
            "look gone; treating as an outage/block, not marking them stale",
            file=sys.stderr,
        )
        repo.touch_seen(adapter.site_id, gone_ids, run_started_at)
        counters["gone_suppressed"] = len(gone_ids)

    newly, stale_count = [], 0
    if not adapter.partial_listing:
        newly = repo.list_newly_stale(adapter.site_id, run_started_at)
        stale_count = repo.mark_stale_not_seen_since(
            adapter.site_id, run_started_at, stale_on=today
        )
    for listing_id, title in newly:
        set_stale_line(str(md_path_for(jobs_dir, adapter.site_id, listing_id, title)), today)
    counters["stale_marked"] = stale_count
    counters["newly_stale"] = len(newly)

    _recheck(adapter, repo, jobs_dir, run_started_at, today, gone_reasons, counters)

    return counters


def run(
    site_ids: list[str],
    repo: JobRepository,
    jobs_dir: str,
    ignore_robots: bool = False,
    raw_dir: str | None = None,
    screenshots_dir: str | None = None,
    on_site_done: Callable[[str, dict], None] | None = None,
    refresh: bool = False,
) -> dict[str, dict]:
    """For each site_id: if not in SITE_REGISTRY, skip with a printed
    warning (to stderr) and continue. If robots_allowed(adapter.base_url) is
    False, skip with a printed warning and continue — unless ignore_robots
    is True, in which case the check is bypassed (with a printed notice, so
    the bypass is always visible in the run's output, not silent). Otherwise
    instantiate the adapter and call run_site(..., raw_dir=raw_dir). Returns
    {site_id: counters_dict} for every site actually run."""
    def work(adapter, run_started_at, counters):
        run_site(
            adapter,
            repo,
            jobs_dir,
            run_started_at,
            raw_dir=raw_dir,
            screenshots_dir=screenshots_dir,
            counters=counters,
            refresh=refresh,
        )

    return _for_sites(site_ids, repo, ignore_robots, on_site_done, work)


def check(
    site_ids: list[str],
    repo: JobRepository,
    jobs_dir: str,
    ignore_robots: bool = False,
    on_site_done: Callable[[str, dict], None] | None = None,
) -> dict[str, dict]:
    """Only check whether stored postings are still open: nothing new is looked
    for. The same 24 hours, expiry rules and rate limits as a scrape."""

    def work(adapter, run_started_at, counters):
        counters.update(seen=0, known=0, rechecked=0, check_failed=0, expired=0)
        today = datetime.now().date().isoformat()
        _recheck(adapter, repo, jobs_dir, run_started_at, today, {}, counters)

    return _for_sites(site_ids, repo, ignore_robots, on_site_done, work)


def _for_sites(site_ids, repo, ignore_robots, on_site_done, work) -> dict[str, dict]:
    """work(adapter, run_started_at, counters) for each site that is allowed and
    not paused for rate limiting; a site's failure does not stop the others."""
    results = {}

    def done(site_id, counters):
        results[site_id] = counters
        if on_site_done is not None:
            on_site_done(site_id, counters)

    for site_id in site_ids:
        if site_id not in SITE_REGISTRY:
            print(f"Warning: Site {site_id} not found in registry", file=sys.stderr)
            continue

        adapter_class = SITE_REGISTRY[site_id]
        if adapter_class.disabled_reason:
            print(f"Notice: {site_id} is disabled: {adapter_class.disabled_reason}", file=sys.stderr)
            done(site_id, {"disabled": adapter_class.disabled_reason})
            continue

        adapter = adapter_class()
        limit = throttle.SiteLimit(repo, site_id)

        if limit.paused_until():
            print(
                f"Notice: {site_id} answered 'too many requests'; left alone until "
                f"{limit.paused_until()}",
                file=sys.stderr,
            )
            done(site_id, {"rate_limited_until": limit.paused_until()})
            continue

        if not robots_allowed(adapter.base_url):
            if ignore_robots:
                print(
                    f"Notice: robots.txt disallows scraping {adapter.base_url}, "
                    "but --ignore-robots was set; proceeding anyway",
                    file=sys.stderr,
                )
            else:
                print(
                    f"Warning: robots.txt disallows scraping {adapter.base_url}",
                    file=sys.stderr,
                )
                continue

        run_started_at = datetime.now().isoformat()
        counters: dict = {}
        try:
            with throttle.limited(limit):
                work(adapter, run_started_at, counters)
        except throttle.RateLimited as exc:
            print(
                f"Warning: {site_id}: too many requests; left alone until {exc.until}, "
                f"then at most {limit.per_minute} requests a minute",
                file=sys.stderr,
            )
            counters["rate_limited_until"] = exc.until
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            print(f"Error: site {site_id} failed: {msg}", file=sys.stderr)
            counters["error"] = msg
        done(site_id, counters)

    return results
